"""Page 7 -> Page 2 feedback loop: the detector actually CONSUMES the active validated reference model.

Runtime tests with the real AnomalyEngine and the real Page 7 registry (synthetic fixture recordings, fake bridge with a write trap). They check that the
z-scores and finding evidence change with the active model, not just a displayed label.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "backend" / "tests"))

from test_torqva_anomaly_detection import Clock, FakeService  # noqa: E402
from test_torqva_continuous_intelligence import make_session  # noqa: E402

from torqva.intelligence import learning_hub as LH  # noqa: E402
from torqva.intelligence.diagnostics import DiagnosticsService  # noqa: E402
from torqva.intelligence.incidents import IncidentRegistry  # noqa: E402
from torqva.intelligence.learning_hub import ContinuousIntelligenceEngine  # noqa: E402

DEV = "FIXTURE-ANOM"            # the fake bridge's device id
RPM = 1125.0                    # mid speed bin (1000-1250), healthy current for the fixtures = 0.4 + rpm/2500 = 0.85 A


def sessions(root: Path, prefix: str, shift: float, device: str = DEV, mode: str = "PHYSICAL", seed0: int = 0):
    root.mkdir(parents=True, exist_ok=True)
    for i in range(10):
        make_session(root, f"{prefix}{i}", mode=mode, seed=seed0 + i, rpm=RPM, cur_shift=shift, device=device)


@pytest.fixture
def rig(tmp_path):
    clock = Clock()
    svc = FakeService(clock)
    diag = DiagnosticsService(svc, IncidentRegistry(None, wall=clock), wall=clock, sessions_dir=tmp_path / "unused")
    store = tmp_path / "p7.json"
    dir_a, dir_b = tmp_path / "A", tmp_path / "B"
    sessions(dir_a, "a", 0.0)
    sessions(dir_b, "b", 0.6, seed0=100)
    eng = ContinuousIntelligenceEngine(diag, wall=time.time, store_path=store, sessions_dir=dir_a)
    diag.continuous = eng
    return clock, svc, diag, eng, dir_a, dir_b, store


def tick(clock, svc, diag, n=25, **kw):
    out = None
    for _ in range(n):
        clock.t += 1.0
        svc.bridge.push(rpm=kw.pop("rpm", RPM) if False else kw.get("rpm", RPM), duty=kw.get("duty", 40.0), volt=24.0, cur=kw.get("cur", 0.85), housing=28.0, vib=0.05)
        out = diag.anomaly.evaluate("PHYSICAL")
    return out


def train_activate(eng, seed=1, activate=True):
    ds = eng.build_dataset("PHYSICAL", "op", seed=seed)
    assert ds["status"] == "READY", ds
    t0 = time.time()
    job = eng.start_training("PHYSICAL", "op", dataset_id=ds["id"], seed=seed, wait=True)
    while job["status"] in ("QUEUED", "RUNNING") and time.time() - t0 < 60:
        time.sleep(0.05)
        job = eng.get_job("PHYSICAL", job["id"])
    assert job["status"] == "COMPLETED", job
    mid = job["model_id"]
    cmp = eng.compare("PHYSICAL", mid, "op")
    if activate:
        assert cmp["verdict"] in ("ELIGIBLE_NO_CHAMPION", "CHALLENGER_BETTER"), cmp
        eng.activate("PHYSICAL", mid, "op")
    return mid, cmp


def cur_signal(res):
    return res["signals"]["current"]


def test_missing_model_preserves_supported_fallback(rig):
    clock, svc, diag, eng, *_ = rig
    res = tick(clock, svc, diag)
    assert res["reference_model"]["active"] is False and res["reference_model"]["code"] == "NO_ACTIVE_MODEL"
    assert not cur_signal(res)["z_basis"].startswith("page7_model") and cur_signal(res)["model_used"] is None
    assert "+p7-" not in res["engine_meta"]["model_version"] if "engine_meta" in res else True
    assert svc.bridge.writes == 0


def test_detector_uses_current_champion_and_names_it(rig):
    clock, svc, diag, eng, *_ = rig
    mid, _ = train_activate(eng)
    res = tick(clock, svc, diag)
    s = cur_signal(res)
    assert s["z_basis"] == f"page7_model_{mid}" and s["model_used"] == mid
    assert res["reference_model"]["applicable"] and res["reference_model"]["id"] == mid and res["reference_model"]["code"] == "APPLICABLE"
    assert f"+p7-{mid}" in str(res)                                                       # the version actually used is in the detection record
    assert abs(s["robust_z"]) < 3.5                                                       # healthy frame: no anomaly on the model baseline
    assert svc.bridge.writes == 0


def test_model_baseline_drives_detection_not_the_rolling_window(rig):
    """A level shift that a rolling window would absorb is still flagged against the model, and the finding names the model."""
    clock, svc, diag, eng, *_ = rig
    mid, _ = train_activate(eng)
    tick(clock, svc, diag, 20, cur=1.45)                                                 # sustained shifted current: rolling stats adapt to it
    res = tick(clock, svc, diag, 10, cur=1.45)
    s = cur_signal(res)
    assert s["model_used"] == mid and abs(s["robust_z"]) >= 3.5
    f = next(a for a in res["anomalies"] if a["signature"] == "ANOMALY_STAT_CURRENT")
    assert f["reference_model"] == mid and any(mid in e for e in f["evidence"])


def test_activating_a_validated_challenger_changes_the_reference_and_rollback_restores(rig):
    clock, svc, diag, eng, dir_a, dir_b, _ = rig
    a, _ = train_activate(eng)
    healthy_a = tick(clock, svc, diag, 12, cur=0.85)
    assert abs(cur_signal(healthy_a)["robust_z"]) < 3.5
    eng.sessions_dir = dir_b                                                              # evidence from a shifted regime -> independent candidate B
    b, cmp = train_activate(eng, seed=2)
    assert cmp["verdict"] == "CHALLENGER_BETTER" and cmp["champion"]["model"] == a       # B genuinely beats A on B's own holdout
    # activation changed the applicable reference WITHOUT any new frame (cache keyed on the model)
    st_now = diag.anomaly.state("PHYSICAL")
    assert st_now["reference_model"]["id"] == b and cur_signal(st_now)["z_basis"] == f"page7_model_{b}"
    res_b = tick(clock, svc, diag, 12, cur=0.85)                                          # 0.85 A is now far from B's 1.45 A baseline
    assert abs(cur_signal(res_b)["robust_z"]) >= 3.5 and cur_signal(res_b)["model_used"] == b
    res_b_shift = tick(clock, svc, diag, 12, cur=1.45)
    assert abs(cur_signal(res_b_shift)["robust_z"]) < 3.5                                 # the shifted level is "normal" for B
    rb = eng.rollback("PHYSICAL", "op", "test")
    assert rb["active_id"] == a
    res_a = tick(clock, svc, diag, 12, cur=0.85)
    assert cur_signal(res_a)["model_used"] == a and abs(cur_signal(res_a)["robust_z"]) < 3.5   # previous reference restored
    assert svc.bridge.writes == 0


def test_candidates_and_shadow_models_are_never_authoritative(rig):
    clock, svc, diag, eng, dir_a, dir_b, _ = rig
    a, _ = train_activate(eng)
    eng.sessions_dir = dir_b
    c, cmp = train_activate(eng, seed=3, activate=False)                                  # trained + compared, NOT activated
    diag.service.bridge.push(rpm=RPM, duty=40.0, volt=24.0, cur=0.85, housing=28.0, vib=0.05)
    eng.diag._history  # noqa: B018 - shadow needs live rows
    eng.shadow_evaluate("PHYSICAL", c, "op")
    res = tick(clock, svc, diag, 5)
    assert res["reference_model"]["id"] == a and cur_signal(res)["model_used"] == a
    assert eng.active_reference("PHYSICAL")["id"] == a
    eng.reject("PHYSICAL", c, "op", "no")
    assert eng.active_reference("PHYSICAL")["id"] == a


def test_unvalidated_model_cannot_be_activated_or_consumed(rig):
    clock, svc, diag, eng, *_ = rig
    ds = eng.build_dataset("PHYSICAL", "op")
    job = eng.start_training("PHYSICAL", "op", dataset_id=ds["id"], wait=True)
    mid = job["model_id"]
    with pytest.raises(LH.LearningError):
        eng.activate("PHYSICAL", mid, "op")                                              # no holdout comparison -> refused
    assert eng.active_reference("PHYSICAL") is None
    assert tick(clock, svc, diag, 3)["reference_model"]["active"] is False
    eng._model("PHYSICAL", mid)["validation"]["passed"] = False                           # even a forced-active record with failed validation is not served
    eng._modes["PHYSICAL"].active_id, eng._model("PHYSICAL", mid)["state"] = mid, "ACTIVE"
    assert eng.active_reference("PHYSICAL") is None


def test_incompatible_device_is_not_consumed(rig, tmp_path):
    clock, svc, diag, eng, *_ = rig
    other = tmp_path / "O"
    sessions(other, "o", 0.0, device="SOME-OTHER-BOARD", seed0=300)
    eng.sessions_dir = other
    train_activate(eng)                                                                   # valid model, but for a different physical board
    res = tick(clock, svc, diag, 5)
    assert res["reference_model"]["active"] is True and res["reference_model"]["applicable"] is False
    assert res["reference_model"]["code"] == "DEVICE_MISMATCH"
    assert cur_signal(res)["model_used"] is None and not cur_signal(res)["z_basis"].startswith("page7_model")   # supported fallback keeps working


def test_unfamiliar_speed_and_stopped_motor_are_not_scored_against_the_model(rig):
    clock, svc, diag, eng, *_ = rig
    train_activate(eng)
    far = tick(clock, svc, diag, 8, rpm=2400.0)
    assert far["reference_model"]["code"] == "UNFAMILIAR_SPEED_BIN" and cur_signal(far)["model_used"] is None
    stopped = tick(clock, svc, diag, 8, rpm=0.0, duty=0.0, cur=0.0)
    assert stopped["reference_model"]["code"] == "MOTOR_NOT_DRIVEN"


def test_schema_and_scope_guards_are_pure_and_strict():
    ok = {"mode": "PHYSICAL", "scope": "PHYSICAL", "device_ids": ["D"], "feature_schema": {"signals": ["current", "voltage", "power"], "bin_rpm": 250.0}, "fit": {"bins": {"4": {}}}}
    assert LH.reference_applicability(ok, "PHYSICAL", "D", 1125.0, 40.0)["applicable"]
    assert LH.reference_applicability({**ok, "feature_schema": {"signals": ["current"], "bin_rpm": 250.0}}, "PHYSICAL", "D", 1125.0, 40.0)["code"] == "SCHEMA_INCOMPATIBLE"
    assert LH.reference_applicability({**ok, "feature_schema": {"signals": ["current", "voltage", "power"], "bin_rpm": 100.0}}, "PHYSICAL", "D", 1125.0, 40.0)["code"] == "SCHEMA_INCOMPATIBLE"
    sim = {**ok, "mode": "SIMULATION", "scope": "SIMULATION_RESEARCH", "device_ids": []}
    assert LH.reference_applicability(sim, "PHYSICAL", "D", 1125.0, 40.0)["code"] == "SCOPE_MISMATCH"          # a simulation model never becomes a physical reference
    assert LH.reference_applicability(ok, "SIMULATION", None, 1125.0, 40.0)["code"] == "SCOPE_MISMATCH"
    assert LH.reference_applicability(None, "PHYSICAL", "D", 1125.0, 40.0)["code"] == "NO_ACTIVE_MODEL"
    assert LH.reference_applicability(ok, "PHYSICAL", None, 1125.0, 40.0)["code"] == "DEVICE_MISMATCH"


def test_simulation_model_never_reaches_physical_detection(rig, tmp_path):
    clock, svc, diag, eng, *_ = rig
    simdir = tmp_path / "S"
    sessions(simdir, "s", 0.0, mode="SIMULATION", seed0=500)
    eng.sessions_dir = simdir
    ds = eng.build_dataset("SIMULATION", "op")
    job = eng.start_training("SIMULATION", "op", dataset_id=ds["id"], wait=True)
    eng.compare("SIMULATION", job["model_id"], "op")
    eng.activate("SIMULATION", job["model_id"], "op")
    assert eng.active_reference("SIMULATION")["scope"] == "SIMULATION_RESEARCH"
    assert eng.active_reference("PHYSICAL") is None
    res = tick(clock, svc, diag, 5)
    assert res["reference_model"]["active"] is False and cur_signal(res)["model_used"] is None


def test_active_model_and_detection_survive_restart(rig):
    clock, svc, diag, eng, dir_a, _, store = rig
    a, _ = train_activate(eng)
    eng2 = ContinuousIntelligenceEngine(diag, wall=time.time, store_path=store, sessions_dir=dir_a)
    assert eng2.active_reference("PHYSICAL")["id"] == a
    diag.continuous = eng2
    res = tick(clock, svc, diag, 5)
    assert cur_signal(res)["model_used"] == a


def test_historical_incident_evidence_keeps_the_model_it_used(rig):
    clock, svc, diag, eng, dir_a, dir_b, _ = rig
    a, _ = train_activate(eng)
    tick(clock, svc, diag, 20, cur=1.45)
    for _ in range(6):
        clock.t += 1.0
        svc.bridge.push(rpm=RPM, duty=40.0, volt=24.0, cur=1.45, housing=28.0, vib=0.05)
        diag.anomaly.evaluate("PHYSICAL", sync_incidents=True)
    def stored():
        return [e for i in diag.registry.list("PHYSICAL") for e in diag.registry.get("PHYSICAL", i["id"])["evidence"] if (e.get("data") or {}).get("reference_model")]
    before = stored()
    assert before and all(e["data"]["reference_model"] == a for e in before)
    eng.sessions_dir = dir_b                                                              # a later activation must not rewrite what was already recorded
    train_activate(eng, seed=2)
    assert [e["data"]["reference_model"] for e in stored()][:len(before)] == [a] * len(before)


def test_offline_payload_also_names_the_model_and_leaks_no_internals(rig):
    clock, svc, diag, eng, *_ = rig
    mid, _ = train_activate(eng)
    svc.bridge.handshake = False                                                          # disconnected: Page 2 serves its offline payload
    res = diag.anomaly.evaluate("PHYSICAL")
    assert res["online"] is False and res["reference_model"]["id"] == mid and res["reference_model"]["applicable"] is False
    assert res["reference_model"]["code"] == "MOTOR_NOT_DRIVEN" and "_fit" not in str(res) and "page7_model" not in res["reference"]
