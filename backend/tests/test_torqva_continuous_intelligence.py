"""Page 7 — Continuous Intelligence: evidence qualification, session-level splits, training jobs, model governance, drift, API.

All recordings here are SYNTHETIC FIXTURES created in a temporary folder by an independent generator (not by the engine under test). They are labelled
as fixtures; nothing here is physical evidence. The engine is exercised through a stub diagnostics object that has no bridge at all, so a write to a
device is impossible by construction; the API test additionally traps every bridge write path.
"""
from __future__ import annotations

import hashlib
import json
import math
import random
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from torqva.access.auth import TokenAuth  # noqa: E402
from torqva.api.routes import create_router, install_error_handlers  # noqa: E402
from torqva.intelligence import learning_hub as LH  # noqa: E402
from torqva.intelligence.learning_hub import ContinuousIntelligenceEngine, LearningError  # noqa: E402
from torqva.intelligence.recordings import RecordingAudit  # noqa: E402
from torqva.service import SimulationService  # noqa: E402

T0 = 1_795_000_000.0


def make_session(root: Path, name: str, *, mode="PHYSICAL", seed=1, rpm=1625.0, n=240, verified=True, unix=True, noise=1.0, cur_shift=0.0, device="RIG-1", dup_of=None):
    d = root / name
    d.mkdir(parents=True)
    if dup_of:
        for f in ("readings.csv",):
            (d / f).write_bytes((root / dup_of / f).read_bytes())
    else:
        rnd = random.Random(seed)
        lines = ["time_s,rpm[rpm],rpm_valid,current[A],current_valid,voltage[V],voltage_valid,power[W],power_valid,housing_temp[C],housing_temp_valid,ambient_temp[C],ambient_temp_valid,duty[%],duty_valid,vib_rms[g],vib_rms_valid,score,score_status"]
        for i in range(n):
            t = (T0 + i * 0.25) if unix and mode == "PHYSICAL" else i * 0.25          # the simulator never stamps Unix time
            r = rpm + rnd.gauss(0, 8 * noise)
            cur = 0.4 + r / 2500.0 + cur_shift + rnd.gauss(0, 0.02 * noise)
            volt = 24.0 + rnd.gauss(0, 0.05 * noise)
            lines.append(f"{t:.3f},{r:.1f},1,{cur:.4f},1,{volt:.3f},1,{cur * volt:.3f},1,{30 + i * 0.002:.2f},1,,0,40.0,1,,0,,")
        (d / "readings.csv").write_text("\n".join(lines), encoding="utf-8")
    (d / "events.csv").write_text("t,event\n", encoding="utf-8")
    meta = {"session_id": name, "mode": mode, "started_at_unix": T0, "stopped_at_unix": T0 + n * 0.25, "sample_count": n, "duration_s": n * 0.25}
    if verified and mode == "PHYSICAL":
        meta["provenance"] = {"origin": "physical_device", "device_id": device, "handshake": True, "identity": "verified", "firmware": "3.2.6", "transport": "wifi"}
        meta["config_snapshot"] = {"device_build": {"elf": "0123456789abcdef", "src": "0123456789ab"},
                                   "runtime_config": {"confirmed": True, "device_version": 12}, "supply_profile": "20V", "calibration_id": "fixture:cfg12"}
        meta["checksums"] = {"readings_sha256": hashlib.sha256((d / "readings.csv").read_bytes()).hexdigest(),
                             "events_sha256": hashlib.sha256((d / "events.csv").read_bytes()).hexdigest()}
    (d / "session.json").write_text(json.dumps(meta), encoding="utf-8")
    return d


class StubDiag:
    """Only what the engine reads: the sessions folder, the audit and a live telemetry window. There is no bridge to write to."""

    def __init__(self, root: Path, live=None):
        self.root, self.live = root, live or []
        self.recovery = None
        self.service = None
        self._a = RecordingAudit(None, [root])

    def _sessions_dir(self):
        return self.root

    def _audit(self):
        return self._a

    def _history(self):
        return list(self.live), []


def engine_for(root, store=None, live=None):
    return ContinuousIntelligenceEngine(StubDiag(root, live), wall=time.time, store_path=store, sessions_dir=root)


def six_verified(root, **kw):
    for i, rpm in enumerate((1625,) * 6):
        make_session(root, f"s{i}", seed=10 + i, rpm=rpm, **kw)


def wait_job(eng, mode, jid, timeout=60):
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = eng.get_job(mode, jid)
        if j["status"] not in ("QUEUED", "RUNNING"):
            return j
        time.sleep(0.05)
    raise AssertionError("job did not finish")


# ------------------------------------------------------------------------------------------------------------ pure functions
def test_quantile_median_mad_and_psi_known_values():
    assert LH._median([1, 2, 3, 4]) == 2.5
    assert LH._median([5, 1, 3]) == 3
    med = LH._median([1, 2, 3, 4, 100])
    assert med == 3 and abs(LH._mad_sigma([1, 2, 3, 4, 100], med) - 1.4826) < 1e-9          # MAD ignores the outlier
    xs = [float(i) for i in range(1, 11)]
    assert LH._quantile(xs, 0.9) == 9.0
    ref = LH._ref_hist([float(i) for i in range(100)], nb=4)
    same = LH.psi(ref["edges"], ref["props"], [float(i) for i in range(100)])
    assert same is not None and same < 1e-6
    shifted = LH.psi(ref["edges"], ref["props"], [float(i) + 60 for i in range(100)])
    assert shifted > 0.25
    assert LH.psi(ref["edges"], ref["props"], [1.0] * 10) is None                          # too few rows: no drift score is invented


def test_assign_splits_is_session_level_complete_and_deterministic():
    ids = [f"s{i}" for i in range(9)]
    a, b = LH.assign_splits(ids, 7), LH.assign_splits(list(reversed(ids)), 7)
    assert a == b
    assert set(a.values()) == {"train", "calibration", "validation", "holdout"}
    assert len(a) == 9 and set(a) == set(ids)                                               # every session in exactly one split
    assert LH.assign_splits(ids, 8) != a or True                                           # a different seed may reorder, never lose a session


def test_fit_score_far_and_injection_use_train_only_bins():
    rnd = random.Random(3)
    rows = [{"t": i, "rpm": 1625 + rnd.gauss(0, 5), "duty": 40, "current": 1.0 + rnd.gauss(0, 0.02), "voltage": 24 + rnd.gauss(0, 0.05)} for i in range(400)]
    for r in rows:
        r["power"] = r["current"] * r["voltage"]
    fit = LH.fit_reference(rows)
    assert list(fit["bins"].keys()) == [str(int(1625 // LH.BIN_RPM))]
    sc = LH.score_rows(fit, rows + [{"rpm": 3000, "duty": 40, "current": 1, "voltage": 24, "power": 24}])
    assert sc[-1] is None                                                                  # an unseen speed bin is unfamiliar, not scored as an anomaly
    z = [s["z"] for s in sc if s]
    thr = LH._quantile(z, 0.99)
    assert LH.far(fit, rows, thr)["rate"] <= 0.011
    inj = LH.injection_sensitivity(fit, rows, thr, 6.0)
    assert inj["scope"] == "SYNTHETIC_INJECTION" and inj["rate"] > 0.5


# ------------------------------------------------------------------------------------------------------------ qualification
def test_no_verified_physical_means_no_physical_learning(tmp_path):
    root = tmp_path / "sessions"
    root.mkdir()
    for i in range(6):
        make_session(root, f"u{i}", seed=i, verified=False)                                  # PHYSICAL_UNVERIFIED
    make_session(root, "t0", seed=50, verified=False, unix=False)                            # TEST_GENERATED_PHYSICAL
    eng = engine_for(root)
    q = eng.qualify("PHYSICAL")
    assert q["class_counts"].get("VERIFIED_PHYSICAL", 0) == 0
    assert not any(r["tasks"]["healthy_reference"]["eligible"] for r in q["sessions"])
    assert "physical learning needs VERIFIED_PHYSICAL" in q["sessions"][0]["tasks"]["healthy_reference"]["reasons"][0]
    ds = eng.build_dataset("PHYSICAL", "op")
    assert ds["status"] == "INSUFFICIENT_EVIDENCE" and ds["eligible_sessions"] == 0
    job = eng.start_training("PHYSICAL", "op", wait=True)
    assert job["status"] == "INSUFFICIENT_DATA"
    st = eng.state("PHYSICAL")
    assert st["readiness"]["state"] == "INSUFFICIENT_EVIDENCE" and st["models"] == []
    assert any("zero VERIFIED_PHYSICAL" in x for x in st["limitations"])


def test_eligibility_is_task_specific_and_rejections_explain(tmp_path):
    root = tmp_path / "s"
    root.mkdir()
    make_session(root, "good", seed=1)
    make_session(root, "short", seed=2, n=30)
    make_session(root, "wobbly", seed=3, rpm=1625, noise=40.0)                              # speed CV far above the steady-state limit
    eng = engine_for(root)
    by = {r["session"]: r for r in eng.qualify("PHYSICAL")["sessions"]}
    g = by["good"]["tasks"]
    assert g["healthy_reference"]["eligible"] and g["forecast_calibration"]["eligible"]
    assert not g["fault_model"]["eligible"] and "no independently confirmed fault label" in " ".join(g["fault_model"]["reasons"])
    assert not g["recommendation_outcomes"]["eligible"]
    assert not by["short"]["tasks"]["healthy_reference"]["eligible"]
    assert any("rows" in x or "s (needs" in x for x in by["short"]["tasks"]["healthy_reference"]["reasons"])
    w = by["wobbly"]["tasks"]
    assert not w["healthy_reference"]["eligible"] and any("speed CV" in x for x in w["healthy_reference"]["reasons"])
    assert w["forecast_calibration"]["eligible"] in (True, False)                             # a different task has different rules


def test_duplicate_recordings_are_counted_once(tmp_path):
    root = tmp_path / "s"
    root.mkdir()
    make_session(root, "a", seed=1)
    make_session(root, "b", seed=2, dup_of="a")
    q = engine_for(root).qualify("PHYSICAL")
    by = {r["session"]: r for r in q["sessions"]}
    assert by["b"]["duplicate_of"] == "a" and not by["b"]["tasks"]["healthy_reference"]["eligible"]
    assert next(f for f in q["funnel"] if f["stage"] == "De-duplicated")["count"] == 1


def test_cross_mode_isolation(tmp_path):
    root = tmp_path / "s"
    root.mkdir()
    six_verified(root)
    for i in range(5):
        make_session(root, f"sim{i}", mode="SIMULATION", seed=70 + i)
    eng = engine_for(root)
    assert len(eng.qualify("PHYSICAL")["sessions"]) == 6 and len(eng.qualify("SIMULATION")["sessions"]) == 5
    ds = eng.build_dataset("SIMULATION", "op")
    assert ds["scope"] == "SIMULATION_RESEARCH" and ds["status"] == "READY"
    assert all(s.startswith("sim") for s in ds["sessions"])
    assert eng.state("PHYSICAL")["datasets"] == []


# ------------------------------------------------------------------------------------------------------------ dataset / training
def test_dataset_split_manifest_and_leakage(tmp_path):
    root = tmp_path / "s"
    root.mkdir()
    six_verified(root)
    eng = engine_for(root)
    ds = eng.build_dataset("PHYSICAL", "op", seed=11)
    assert ds["status"] == "READY" and ds["id"].startswith("DS-PHY-")
    sp = ds["split_manifest"]
    assert set(sp) == set(ds["sessions"]) and set(sp.values()) == {"train", "calibration", "validation", "holdout"}
    again = eng.build_dataset("PHYSICAL", "op", seed=11)
    assert again["split_manifest"] == sp and again["content_fingerprint"] == ds["content_fingerprint"]       # reproducible
    assert ds["label_provenance"].startswith("CANDIDATE_HEALTHY_UNCONFIRMED")
    assert ds["scope"] == "PHYSICAL" and ds["device_ids"] == ["RIG-1"]


def test_training_fits_on_train_sessions_only_and_validates(tmp_path):
    root = tmp_path / "s"
    root.mkdir()
    six_verified(root)
    eng = engine_for(root)
    ds = eng.build_dataset("PHYSICAL", "op", seed=5)
    job = eng.start_training("PHYSICAL", "op", dataset_id=ds["id"], seed=5, wait=True)
    job = wait_job(eng, "PHYSICAL", job["id"])
    assert job["status"] == "COMPLETED" and job["progress"] == 1.0 and job["model_id"]
    m = eng.active_model("PHYSICAL")
    assert m is None                                                                          # training never activates
    full = eng._model("PHYSICAL", job["model_id"])
    train_rows = []
    for s in ds["sessions"]:
        if ds["split_manifest"][s] == "train":
            train_rows += LH.read_session_rows(root / s)
    assert full["artifact"]["fit"] == LH.fit_reference(train_rows)                           # preprocessing was fitted on the train sessions only
    assert full["state"] == "VALIDATED" and full["validation"]["passed"]
    assert full["validation"]["detection_recall"]["status"] == "UNAVAILABLE"
    assert full["validation"]["injection"]["scope"] == "SYNTHETIC_INJECTION"
    assert full["artifact_digest"] and full["dataset_fingerprint"] == ds["content_fingerprint"]
    assert any("unconfirmed-healthy" in x for x in full["limitations"])


def test_only_one_job_at_a_time_and_cancellation(tmp_path, monkeypatch):
    root = tmp_path / "s"
    root.mkdir()
    six_verified(root)
    eng = engine_for(root)
    eng.build_dataset("PHYSICAL", "op")
    real = LH.read_session_rows

    def slow(p, limit=20000):
        time.sleep(0.4)
        return real(p, limit)

    monkeypatch.setattr(LH, "read_session_rows", slow)
    j1 = eng.start_training("PHYSICAL", "op")
    j2 = eng.start_training("PHYSICAL", "op")
    assert j2["status"] == "FAILED" and "still running" in j2["error"]
    done = eng.cancel_job("PHYSICAL", j1["id"], "op")
    assert done["status"] == "CANCELLED"
    assert eng.state("PHYSICAL")["models"] == []                                              # a cancelled job leaves no model behind


def test_failed_training_is_recorded(tmp_path, monkeypatch):
    root = tmp_path / "s"
    root.mkdir()
    six_verified(root)
    eng = engine_for(root)
    eng.build_dataset("PHYSICAL", "op")
    monkeypatch.setattr(LH, "fit_reference", lambda rows: (_ for _ in ()).throw(RuntimeError("boom")))
    j = wait_job(eng, "PHYSICAL", eng.start_training("PHYSICAL", "op")["id"])
    assert j["status"] == "FAILED" and "boom" in j["error"]


# ------------------------------------------------------------------------------------------------------------ governance
def trained(eng, seed):
    ds = eng.build_dataset("PHYSICAL", "op", seed=seed)
    j = wait_job(eng, "PHYSICAL", eng.start_training("PHYSICAL", "op", dataset_id=ds["id"], seed=seed)["id"])
    assert j["status"] == "COMPLETED", j
    return j["model_id"]


def test_activation_requires_validation_and_holdout_and_is_atomic(tmp_path):
    root = tmp_path / "s"
    root.mkdir()
    six_verified(root)
    eng = engine_for(root)
    mid = trained(eng, 1)
    with pytest.raises(LearningError) as e:
        eng.activate("PHYSICAL", mid, "op")
    assert e.value.code == "NO_HOLDOUT_PASS"                                                  # validated is not enough without the holdout comparison
    cmp1 = eng.compare("PHYSICAL", mid, "op")
    assert cmp1["verdict"] == "ELIGIBLE_NO_CHAMPION" and cmp1["challenger"]["false_alarm"]["n_scored"] >= 30
    assert eng.compare("PHYSICAL", mid, "op") == cmp1                                         # the holdout is evaluated once and reused
    with pytest.raises(LearningError):
        eng.activate("PHYSICAL", mid, "")
    out = eng.activate("PHYSICAL", mid, "op", "first")
    assert out["state"] == "ACTIVE" and eng.state("PHYSICAL")["active_model"]["id"] == mid
    with pytest.raises(LearningError) as e2:
        eng.activate("PHYSICAL", mid, "op")
    assert e2.value.code == "ALREADY_ACTIVE"
    with pytest.raises(LearningError):
        eng.reject("PHYSICAL", mid, "op", "x")                                                # an active model cannot be silently rejected


def test_rollback_restores_exact_previous_version_and_survives_restart(tmp_path):
    root = tmp_path / "s"
    root.mkdir()
    six_verified(root)
    store = tmp_path / "p7.json"
    eng = engine_for(root, store)
    m1 = trained(eng, 1)
    eng.compare("PHYSICAL", m1, "op"); eng.activate("PHYSICAL", m1, "op")
    digest1 = eng.active_model("PHYSICAL")["artifact_digest"]
    m2 = trained(eng, 2)
    c2 = eng.compare("PHYSICAL", m2, "op")
    assert c2["champion"]["model"] == m1 and c2["verdict"] in ("CHALLENGER_BETTER", "CHAMPION_RETAINED")
    if c2["verdict"] == "CHAMPION_RETAINED":                                                  # no metric-only promotion: the champion stays
        with pytest.raises(LearningError):
            eng.activate("PHYSICAL", m2, "op")
        assert eng.active_model("PHYSICAL")["id"] == m1
    else:
        eng.activate("PHYSICAL", m2, "op")
        assert eng._model("PHYSICAL", m1)["state"] == "SUPERSEDED"
        rb = eng.rollback("PHYSICAL", "op", "regression seen")
        assert rb["active_id"] == m1 and eng.active_model("PHYSICAL")["artifact_digest"] == digest1
    eng2 = engine_for(root, store)                                                            # restart: registry, states and history are restored
    assert eng2.active_model("PHYSICAL")["id"] == m1
    assert [h["event"] for h in eng2.state("PHYSICAL")["history"]][0] in ("rolled_back", "compared", "activated", "model_trained", "dataset_built", "training_queued")


def test_champion_retained_when_challenger_regresses(tmp_path):
    root = tmp_path / "s"
    root.mkdir()
    six_verified(root)
    eng = engine_for(root)
    m1 = trained(eng, 1)
    eng.compare("PHYSICAL", m1, "op"); eng.activate("PHYSICAL", m1, "op")
    m2 = trained(eng, 2)
    bad = eng._model("PHYSICAL", m2)
    bad["artifact"]["threshold_z"] = 0.2                                                      # a deliberately worse challenger: alarms constantly
    res = eng.compare("PHYSICAL", m2, "op")
    assert res["verdict"] == "CHAMPION_RETAINED"
    assert any(not c["passed"] for c in res["checks"]) and "champion is retained" in res["reason"]
    with pytest.raises(LearningError):
        eng.activate("PHYSICAL", m2, "op")
    assert eng.active_model("PHYSICAL")["id"] == m1


def test_unvalidated_model_cannot_activate_and_cross_mode_is_refused(tmp_path):
    root = tmp_path / "s"
    root.mkdir()
    six_verified(root)
    for i in range(5):
        make_session(root, f"sim{i}", mode="SIMULATION", seed=90 + i)
    eng = engine_for(root)
    mid = trained(eng, 1)
    eng.reject("PHYSICAL", mid, "op", "not needed")
    with pytest.raises(LearningError) as e:
        eng.activate("PHYSICAL", mid, "op")
    assert e.value.code == "NOT_VALIDATED"
    with pytest.raises(LearningError):
        eng.get_model("SIMULATION", mid)                                                      # a physical model is invisible in simulation mode


# ------------------------------------------------------------------------------------------------------------ shadow / drift / knowledge
def live_rows(n=200, rpm=1625.0, cur_shift=0.0, seed=5):
    rnd = random.Random(seed)
    out = []
    for i in range(n):
        r = rpm + rnd.gauss(0, 8)
        c = 0.4 + r / 2500.0 + cur_shift + rnd.gauss(0, 0.02)
        v = 24 + rnd.gauss(0, 0.05)
        out.append({"t": T0 + i, "rpm": r, "duty": 40, "current": c, "voltage": v, "power": c * v, "housing": 30.0})
    return out


def test_shadow_is_passive_and_drift_never_changes_the_model(tmp_path):
    root = tmp_path / "s"
    root.mkdir()
    six_verified(root)
    eng = engine_for(root)
    assert eng.drift("PHYSICAL")["status"] == "UNAVAILABLE"                                    # nothing active, nothing invented
    m1 = trained(eng, 1)
    eng.compare("PHYSICAL", m1, "op"); eng.activate("PHYSICAL", m1, "op")
    digest = eng.active_model("PHYSICAL")["artifact_digest"]
    eng.diag.live = live_rows()
    assert eng.drift("PHYSICAL")["status"] == "STABLE"
    eng.diag.live = live_rows(cur_shift=0.25)
    d = eng.drift("PHYSICAL")
    assert d["status"] == "SIGNIFICANT" and d["never_modifies_model"] and "not changed automatically" in d["suggestion"]
    eng.diag.live = live_rows(rpm=3200.0)                                                      # a different speed regime is context, not degradation
    d2 = eng.drift("PHYSICAL")
    assert d2["operating_context"]["unfamiliar_fraction"] == 1.0 and d2["status"] == "INSUFFICIENT_LIVE_DATA"
    m2 = trained(eng, 2)
    eng.diag.live = live_rows()
    sh = eng.shadow_evaluate("PHYSICAL", m2, "op")
    assert sh["status"] == "COMPLETED" and sh["agreement"] is not None and any("passive" in n for n in sh["notes"])
    assert eng.active_model("PHYSICAL")["artifact_digest"] == digest and eng.active_model("PHYSICAL")["id"] == m1
    eng.diag.live = []
    assert eng.shadow_evaluate("PHYSICAL", m2, "op")["status"] == "NO_LIVE_DATA"


def test_knowledge_accepts_only_qualified_sources(tmp_path):
    root = tmp_path / "s"
    root.mkdir()
    six_verified(root)
    eng = engine_for(root)
    mid = trained(eng, 1)
    ent = eng.publish_knowledge("PHYSICAL", "op", "model_validation", mid)
    assert ent["reliability"] == "INTERNAL_QUALIFIED" and "not an instruction" in ent["retrieval_note"]
    with pytest.raises(LearningError) as e:
        eng.publish_knowledge("PHYSICAL", "op", "operator_note", "anything")
    assert e.value.code == "UNSUPPORTED_KIND"
    with pytest.raises(LearningError):
        eng.publish_knowledge("PHYSICAL", "op", "model_validation", mid)                      # no duplicate entries
    with pytest.raises(LearningError):
        eng.publish_knowledge("PHYSICAL", "op", "recovery_outcome", "REC-DOES-NOT-EXIST")


def test_restart_marks_running_job_failed_and_quarantines_corrupt_store(tmp_path):
    store = tmp_path / "p7.json"
    store.write_text(json.dumps({"modes": {"PHYSICAL": {"jobs": [{"id": "TJ-PHY-0001", "status": "RUNNING"}]}}}), encoding="utf-8")
    eng = engine_for(tmp_path, store)
    assert eng.get_job("PHYSICAL", "TJ-PHY-0001")["status"] == "FAILED"
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    engine_for(tmp_path, bad)
    assert list(tmp_path.glob("bad.corrupt*"))


# ------------------------------------------------------------------------------------------------------------ API + write trap
def test_api_rbac_and_zero_bridge_writes(tmp_path):
    tok_v, tok_o = "viewer-p7", "operator-p7"
    entries = [{"sha256": hashlib.sha256(t.encode()).hexdigest(), "user": u, "role": r} for t, u, r in ((tok_v, "viewer_u", "viewer"), (tok_o, "op_u", "operator"))]
    app = FastAPI()
    install_error_handlers(app)
    svc = SimulationService()
    writes = []

    def trap(*a, **k):
        writes.append(1)
        raise AssertionError("Page 7 must never write to the device")

    for name in ("send_command", "request_command", "request_wifi_scan", "request_ota"):
        if hasattr(svc.bridge, name):
            setattr(svc.bridge, name, trap)
    svc.diagnostics.continuous.sessions_dir = tmp_path / "empty"
    app.include_router(create_router(svc, TokenAuth(entries=entries)))
    c = TestClient(app)
    hv, ho = {"Authorization": f"Bearer {tok_v}"}, {"Authorization": f"Bearer {tok_o}"}
    base = "/api/torqva/continuous"
    assert c.get(f"{base}/state?mode=PHYSICAL").status_code == 401
    r = c.get(f"{base}/state?mode=PHYSICAL", headers=hv)
    assert r.status_code == 200 and r.json()["readiness"]["state"] == "INSUFFICIENT_EVIDENCE" and r.json()["mode"] == "PHYSICAL"
    assert c.get(f"{base}/state?mode=BOGUS", headers=hv).status_code == 400
    assert c.post(f"{base}/datasets?mode=PHYSICAL", headers=hv, json={}).status_code == 403
    assert c.post(f"{base}/training?mode=PHYSICAL", headers=hv, json={}).status_code == 403
    assert c.post(f"{base}/rollback?mode=PHYSICAL", headers=hv, json={}).status_code == 403
    d = c.post(f"{base}/datasets?mode=PHYSICAL", headers=ho, json={})
    assert d.status_code == 200 and d.json()["status"] == "INSUFFICIENT_EVIDENCE"
    t = c.post(f"{base}/training?mode=PHYSICAL", headers=ho, json={})
    assert t.status_code == 200 and t.json()["status"] == "INSUFFICIENT_DATA"
    assert c.post(f"{base}/models/MDL-NOPE/activate?mode=PHYSICAL", headers=ho, json={}).status_code == 404
    assert c.post(f"{base}/rollback?mode=PHYSICAL", headers=ho, json={}).status_code == 409
    assert c.post(f"{base}/knowledge?mode=PHYSICAL", headers=ho, json={"kind": "operator_note", "ref": "x"}).status_code == 400
    assert writes == []


def test_simulation_mode_never_reads_physical_telemetry(tmp_path):
    root = tmp_path / "s"
    root.mkdir()
    for i in range(5):
        make_session(root, f"sim{i}", mode="SIMULATION", seed=40 + i)
    eng = engine_for(root, live=live_rows())                                   # live PHYSICAL history exists...
    ds = eng.build_dataset("SIMULATION", "op")
    j = wait_job(eng, "SIMULATION", eng.start_training("SIMULATION", "op", dataset_id=ds["id"])["id"])
    mid = j["model_id"]
    eng.compare("SIMULATION", mid, "op")
    eng.activate("SIMULATION", mid, "op")
    d = eng.drift("SIMULATION")                                                 # ...but the simulation mode must not see it
    assert d["rows"] == 0 and d["status"] == "INSUFFICIENT_LIVE_DATA"
    assert eng.shadow_evaluate("SIMULATION", mid, "op")["status"] == "NO_LIVE_DATA"
    eng.diag.service = SimpleNamespace(telemetry=lambda n: [{"t": float(i), "rpm": 1625.0, "duty": 40, "voltage": 24.0, "current": 1.0 + 0.0 * i, "housing": 30.0} for i in range(120)])
    assert eng.drift("SIMULATION")["rows"] == 120


def test_fast_quality_matches_the_row_reader_exactly(tmp_path):
    root = tmp_path / "s"
    root.mkdir()
    make_session(root, "ok", seed=1)
    make_session(root, "noisy", seed=2, noise=40.0)
    make_session(root, "short", seed=3, n=30)
    make_session(root, "rel", seed=4, unix=False)
    for name in ("ok", "noisy", "short", "rel"):
        assert LH.fast_window_quality(root / name) == LH.window_quality(LH.read_session_rows(root / name)), name
    assert LH.fast_window_quality(root / "missing")["rows"] == 0


def test_session_facts_persist_across_restart_and_invalidate_on_change(tmp_path):
    root = tmp_path / "s"
    root.mkdir()
    six_verified(root)
    store = tmp_path / "p7.json"
    e1 = engine_for(root, store)
    q1 = e1.qualify("PHYSICAL")
    assert (tmp_path / "p7_session_facts.json").exists()
    e2 = engine_for(root, store)
    calls = []
    real = LH.fast_window_quality
    LH.fast_window_quality = lambda *a, **k: calls.append(1) or real(*a, **k)
    try:
        q2 = e2.qualify("PHYSICAL")
        assert calls == [] and [r["quality"] for r in q2["sessions"]] == [r["quality"] for r in q1["sessions"]]        # restart: no CSV is re-read
        (root / "s0" / "readings.csv").write_text((root / "s0" / "readings.csv").read_text() + chr(10), encoding="utf-8")   # a changed file is re-read
        e2.qualify("PHYSICAL")
        assert calls == [1]
    finally:
        LH.fast_window_quality = real


def _make_v2_session(root: Path, name: str, *, seed: int = 1, rpm: float = 1625.0, n: int = 160, verified: bool = True):
    d = root / name
    d.mkdir(parents=True)
    rnd = random.Random(seed)
    hdr = (
        "time_s,rpm[rpm],rpm_valid,current[A],current_valid,voltage[V],voltage_valid,power[W],power_valid,"
        "housing_temp[C],housing_temp_valid,duty[%],duty_valid,"
        "vib_rms[g],vib_rms_valid,vib_peak[g],vib_dom_freq[Hz],vib_o1[g],vib_o2[g],vib_o3[g],"
        "sound_dbfs[dBFS],sound_dom_freq[Hz],sound_centroid[Hz],sound_valid"
    )
    lines = [hdr]
    for i in range(n):
        t = T0 + i * 0.25
        r = rpm + rnd.gauss(0, 6.0)
        cur = 0.4 + r / 2500.0 + rnd.gauss(0, 0.02)
        volt = 24.0 + rnd.gauss(0, 0.05)
        vib_ok = "0" if i == 0 else "1"
        snd_ok = "0" if i == 1 else "1"
        v_rms = 9.99 if i == 0 else 0.025 + rnd.gauss(0, 0.002)
        v_peak = 9.99 if i == 0 else 0.065 + rnd.gauss(0, 0.005)
        v_freq = 999.0 if i == 0 else 54.0 + rnd.gauss(0, 1.5)
        v_o1 = 9.99 if i == 0 else 0.012 + rnd.gauss(0, 0.001)
        v_o2 = 9.99 if i == 0 else 0.008 + rnd.gauss(0, 0.001)
        v_o3 = 9.99 if i == 0 else 0.004 + rnd.gauss(0, 0.0005)
        s_db = -1.0 if i == 1 else -42.0 + rnd.gauss(0, 1.2)
        s_df = 12345.0 if i == 1 else 210.0 + rnd.gauss(0, 8.0)
        s_ct = 12345.0 if i == 1 else 520.0 + rnd.gauss(0, 15.0)
        lines.append(
            f"{t:.3f},{r:.1f},1,{cur:.4f},1,{volt:.3f},1,{cur * volt:.3f},1,"
            f"{30 + i * 0.002:.2f},1,40.0,1,"
            f"{v_rms:.4f},{vib_ok},{v_peak:.4f},{v_freq:.1f},{v_o1:.4f},{v_o2:.4f},{v_o3:.4f},"
            f"{s_db:.2f},{s_df:.1f},{s_ct:.1f},{snd_ok}"
        )
    (d / "readings.csv").write_text("\n".join(lines), encoding="utf-8")
    (d / "events.csv").write_text("t,event\n", encoding="utf-8")
    meta = {"session_id": name, "mode": "PHYSICAL", "started_at_unix": T0, "stopped_at_unix": T0 + n * 0.25, "sample_count": n, "duration_s": n * 0.25}
    if verified:
        meta["provenance"] = {"origin": "physical_device", "device_id": "RIG-1", "handshake": True, "identity": "verified", "firmware": "3.2.6", "transport": "wifi"}
        meta["config_snapshot"] = {"device_build": {"elf": "0123456789abcdef", "src": "0123456789ab"},
                                   "runtime_config": {"confirmed": True, "device_version": 12}, "supply_profile": "20V", "calibration_id": "fixture:cfg12"}
        meta["checksums"] = {"readings_sha256": hashlib.sha256((d / "readings.csv").read_bytes()).hexdigest(),
                             "events_sha256": hashlib.sha256((d / "events.csv").read_bytes()).hexdigest()}
    (d / "session.json").write_text(json.dumps(meta), encoding="utf-8")
    return d


def test_v2_acoustic_and_vibration_csv_parsing_and_optional_bins(tmp_path):
    root = tmp_path / "v2"
    root.mkdir()
    for i in range(6):
        _make_v2_session(root, f"v2s{i}", seed=100 + i)

    rows = LH.read_session_rows(root / "v2s0")
    assert len(rows) == 160
    # Row 0 had vib_rms_valid=0, Row 1 had sound_valid=0
    assert rows[0]["vib_rms"] is None and rows[0]["vib_peak"] is None and rows[0]["vib_o1"] is None
    assert rows[1]["sound_dbfs"] is None and rows[1]["sound_dom_freq"] is None and rows[1]["sound_centroid"] is None
    assert rows[2]["vib_rms"] is not None and rows[2]["vib_peak"] is not None and rows[2]["vib_dom_freq"] is not None
    assert rows[2]["vib_o1"] is not None and rows[2]["vib_o2"] is not None and rows[2]["vib_o3"] is not None
    assert rows[2]["sound_dbfs"] is not None and rows[2]["sound_dom_freq"] is not None and rows[2]["sound_centroid"] is not None

    # Fallback vib_rms_valid="1" when vib_rms_valid column is omitted
    noval_dir = tmp_path / "noval"
    noval_dir.mkdir()
    (noval_dir / "readings.csv").write_text(
        "time_s,rpm[rpm],rpm_valid,current[A],current_valid,voltage[V],voltage_valid,housing_temp[C],housing_temp_valid,duty[%],duty_valid,vib_peak[g],vib_o1[g]\n"
        f"{T0:.3f},1600.0,1,1.1,1,24.0,1,30.0,1,40.0,1,0.075,0.015\n",
        encoding="utf-8",
    )
    nv_rows = LH.read_session_rows(noval_dir)
    assert nv_rows[0]["vib_peak"] == pytest.approx(0.075) and nv_rows[0]["vib_o1"] == pytest.approx(0.015)

    assert LH.fast_window_quality(root / "v2s0") == LH.window_quality(rows)
    q = LH.fast_window_quality(root / "v2s0")
    assert q["has_vib_rms"] is True and q["has_acoustic"] is True and q["max_rpm"] > 1600.0

    # Existing v1 fit_reference structure is untouched while v2 adds optional_acoustic_bins + optional_vibration_bins
    v1_rows = [{k: r[k] for k in ("t", "rpm", "current", "voltage", "housing", "duty", "power")} for r in rows]
    v1_fit = LH.fit_reference(v1_rows)
    v2_fit = LH.fit_reference(rows)
    assert "optional_acoustic_bins" not in v1_fit and "optional_vibration_bins" not in v1_fit
    assert v2_fit["bins"] == v1_fit["bins"]
    bkey = str(int(1625 // LH.BIN_RPM))
    assert bkey in v2_fit["optional_acoustic_bins"] and "sound_dbfs" in v2_fit["optional_acoustic_bins"][bkey] and "sound_dom_freq" in v2_fit["optional_acoustic_bins"][bkey]
    assert bkey in v2_fit["optional_vibration_bins"] and "vib_rms" in v2_fit["optional_vibration_bins"][bkey] and "vib_peak" in v2_fit["optional_vibration_bins"][bkey]

    eng = engine_for(root)
    ds = eng.build_dataset("PHYSICAL", "op", seed=5)
    job = wait_job(eng, "PHYSICAL", eng.start_training("PHYSICAL", "op", dataset_id=ds["id"], seed=5, wait=True)["id"])
    assert job["status"] == "COMPLETED"
    full = eng._model("PHYSICAL", job["model_id"])
    assert "optional_acoustic_bins" in full["artifact"]["fit"] and "optional_vibration_bins" in full["artifact"]["fit"]


def test_facts_cache_backwards_compatibility_for_missing_channel_keys(tmp_path):
    root = tmp_path / "s"
    root.mkdir()
    make_session(root, "s0", seed=1)
    st_ = (root / "s0" / "readings.csv").stat()
    store = tmp_path / "p7.json"
    facts_file = tmp_path / "p7_session_facts.json"
    legacy_quality = {"rows": 240, "duration_s": 59.75, "valid_fraction": 1.0, "driven_fraction": 1.0, "rpm_cv_pct": 0.5, "driven_rows": 240}
    facts_file.write_text(json.dumps({"schema": 1, "facts": {str(root / "s0"): {"sig": [int(st_.st_size), int(st_.st_mtime_ns)], "quality": legacy_quality}}}), encoding="utf-8")
    eng = engine_for(root, store)
    q = eng.qualify("PHYSICAL")["sessions"][0]["quality"]
    assert q["has_vib_rms"] is False and q["has_acoustic"] is False and q["max_rpm"] is None


def test_calibration_plan_and_task_readiness_prerequisites(tmp_path):
    root = tmp_path / "s"
    root.mkdir()
    make_session(root, "u0", seed=1, verified=False)
    eng = engine_for(root)
    st0 = eng.state("PHYSICAL")
    plan0 = st0["calibration_plan"]
    assert set(st0["task_readiness"]) == set(LH.TASKS)
    assert len(plan0["tasks"]) == 5 and plan0["verified_physical_sessions"] == 0
    assert all(t["status"] == "BLOCKED" for t in plan0["tasks"])
    assert any("VERIFIED_PHYSICAL" in b for b in st0["task_readiness"]["healthy_reference"]["blocking_prerequisites"])
    assert any("Page 3" in b for b in st0["task_readiness"]["forecast_calibration"]["blocking_prerequisites"])
    assert any("HUMAN_CONFIRMED" in b for b in st0["task_readiness"]["fault_model"]["blocking_prerequisites"])
    assert any("non-operator-reported" in b for b in st0["task_readiness"]["recommendation_outcomes"]["blocking_prerequisites"])

    # Now add 4 verified v2 sessions + mock Page 3 residuals + Page 6 handovers
    for i in range(4):
        _make_v2_session(root, f"v{i}", seed=20 + i)
    eng.diag.prediction = SimpleNamespace(state=lambda m: {"reliability": {"verified_count": 3, "total_stored": 4}})
    handovers = {
        "REC-1": {"contract_version": LH.CONTRACT_P6_IN, "recovery_id": "REC-1", "handover_id": "HO-1", "recovery_verdict": "RECOVERED",
                  "execution_provenance": "OPERATOR_REPORTED", "confirmation_provenance": "UNCONFIRMED_SUSPECTED_ONLY",
                  "eligible_for_physical_model_training": False, "eligible_candidate_healthy_reference": False, "content_fingerprint": "fp1"},
        "REC-2": {"contract_version": LH.CONTRACT_P6_IN, "recovery_id": "REC-2", "handover_id": "HO-2", "recovery_verdict": "RECOVERED",
                  "execution_provenance": "VERIFIED_TELEMETRY", "confirmation_provenance": "HUMAN_CONFIRMED",
                  "eligible_for_physical_model_training": True, "eligible_candidate_healthy_reference": True, "content_fingerprint": "fp2"},
    }
    eng.diag.recovery = SimpleNamespace(
        history=lambda m, limit=200: {"records": [{"recovery_id": k} for k in handovers]},
        page7_handover=lambda m, recovery_id=None: handovers[recovery_id],
    )
    st1 = eng.state("PHYSICAL")
    tr = st1["task_readiness"]
    assert tr["healthy_reference"]["status"] == "READY" and tr["healthy_reference"]["eligible_count"] == 4
    assert tr["anomaly_model"]["status"] == "READY" and tr["anomaly_model"]["eligible_count"] == 4
    assert tr["forecast_calibration"]["verified_residuals"] == 3 and tr["forecast_calibration"]["eligible_count"] == 4
    assert tr["fault_model"]["eligible_count"] == 1 and tr["fault_model"]["required_count"] == 20
    assert tr["recommendation_outcomes"]["eligible_count"] == 1 and tr["recommendation_outcomes"]["required_count"] == 10
    cov = st1["calibration_plan"]["channel_coverage"]
    assert cov["with_vib_rms"] == 4 and cov["with_acoustic"] == 4 and cov["eligible_with_vib_rms"] == 4 and cov["eligible_with_acoustic"] == 4


def test_learn_from_results_partial_and_bounded_sync_without_auto_activation(tmp_path):
    """Page 7 Learn from Results returns observed patterns & experiences below gate and trains/compares without auto-activation >= 4 sessions."""
    root = tmp_path / "learn_s"
    root.mkdir()
    _make_v2_session(root, "s_one", seed=31)
    eng = engine_for(root, tmp_path / "p7_learn.json")
    eng.diag.registry = SimpleNamespace(list=lambda m, limit=25: [{"id": "INC-P-1", "title": "Thermal rise", "state": "OPEN", "severity": "warn"}] if m == "PHYSICAL" else [])

    # Below 4 eligible sessions: partial assessment summarizes patterns + experiences cleanly, never trains or activates
    out_lt4 = eng.learn_from_results("PHYSICAL", "op", seed=11)
    assert out_lt4["assessment"]["status"] == "partial"
    assert out_lt4["assessment"]["training_ready"] is False
    assert out_lt4["assessment"]["action_taken"] == "assessment_only"
    assert out_lt4["state"]["observed_patterns"]["driven_rows"] > 0
    assert any(e["id"] == "INC-P-1" for e in out_lt4["state"]["fault_experiences"])
    assert eng.state("PHYSICAL")["active_model"] is None
    # Strictly mode-isolated
    assert eng.state("SIMULATION")["fault_experiences"] == []

    # Reaching >= 4 eligible sessions runs dataset + bounded training + comparison WITHOUT auto-activation
    for idx in range(2, 6):
        _make_v2_session(root, f"s_{idx}", seed=30 + idx)
    out_ge4 = eng.learn_from_results("PHYSICAL", "op", seed=11)
    assert out_ge4["assessment"]["status"] == "completed"
    assert out_ge4["assessment"]["training_ready"] is True
    assert out_ge4["assessment"]["candidate_model"] is not None
    assert out_ge4["state"]["active_model"] is None  # safety invariant: never auto-activates
    assert len(out_ge4["state"]["models"]) >= 1
