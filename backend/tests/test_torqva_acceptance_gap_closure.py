"""TORQVA V2.0 — Final Acceptance & Gap Closure Verification Suite.

Covers (strictly software + mock-device, zero real COM ports, zero real motor commands):
  1. Section 4: Frozen genuinely untouched held-out synthetic scenarios across 11 operational conditions.
  2. Section 7: End-to-end future physical data readiness workflow:
     Record (SessionRecorder v2 with provenance + FIFO vib + INMP441 acoustic + RFID) -> Qualify -> Calibrate -> Learn -> Validate -> Activate/Rollback -> Evaluate.
  3. Section 9: Control-path independence — manual START/STOP/SET_SPEED remain unblocked while intelligence engines run concurrently, flag faults, have zero models, or raise exceptions.
"""
from __future__ import annotations

import concurrent.futures
import hashlib
import json
import random
import shutil
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from torqva.access.auth import TokenAuth
from torqva.api.routes import create_router
from torqva.intelligence import measurements as M
from torqva.intelligence.bench_harness import Rig
from torqva.intelligence.learning_hub import ContinuousIntelligenceEngine
from torqva.intelligence.recordings import RecordingAudit
from torqva.service import SimulationService
from torqva.telemetry.recording import SessionRecorder


# --------------------------------------------------------------------------- Section 4: Frozen untouched held-out suite
# Written and frozen before evaluation; never used to tune any parameter.
UNTOUCHED_HELD_OUT_SCENARIOS = (
    ("U1", "healthy_steady_1500"),
    ("U2", "normal_speed_step_1500_to_2600"),
    ("U3", "gradual_current_degradation"),
    ("U4", "conflicting_high_speed_cool_nominal_v"),
    ("U5", "housing_sensor_fault_invalid"),
    ("U6", "missing_rpm_measurement"),
    ("U7", "acoustic_disturbance_clipped_mic_only"),
    ("U8", "healthy_low_speed_650"),
    ("U9", "partial_recovery_no_ref"),
    ("U10", "false_recovery_shifted_duty"),
    ("U11", "unfamiliar_operating_condition_vs_ref"),
)


def test_section4_untouched_held_out_scenarios(tmp_path: Path):
    """Evaluate all 11 frozen untouched synthetic conditions cleanly without tuning or device writes."""
    results: Dict[str, Any] = {}

    # U1: Healthy steady 1500 RPM
    r1 = Rig(tmp_path / "u1")
    r1.push(steps=20, rpm=1500.0, cur=0.95, volt=24.0, housing=31.0, accel=0.02)
    an1 = r1.diag.anomaly.state("PHYSICAL")
    inv1 = r1.diag.investigation.refresh("PHYSICAL")
    assert not any(a.get("severity") in ("warn", "crit") for a in an1["anomalies"])
    assert not any(h["status"] in ("SUPPORTED", "CONFIRMED") for h in inv1["hypotheses"] if h["category"] != "unknown_insufficient_evidence")
    assert r1.writes == 0
    results["U1"] = "clean_healthy"

    # U2: Normal speed transition 1500 -> 2600 RPM inside 0-3000 RPM
    r2 = Rig(tmp_path / "u2")
    r2.push(steps=15, rpm=1500.0, cur=0.95, volt=24.0, housing=31.0, accel=0.02)
    r2.push(steps=6, rpm=2600.0, cur=1.42, volt=24.0, housing=31.5, accel=0.025)
    an2 = r2.diag.anomaly.state("PHYSICAL")
    assert not any(a.get("severity") in ("warn", "crit") for a in an2["anomalies"])
    assert an2["signals"]["rpm"]["z_basis"] == "unfamiliar_operating_regime"
    results["U2"] = "no_false_speed_step_alarm"

    # U3: Gradual current degradation (+0.022 A/s over 60 steps after baseline)
    r3 = Rig(tmp_path / "u3")
    r3.push(steps=20, rpm=1800.0, cur=1.05, volt=24.0, housing=32.0, accel=0.02)
    for k in range(60):
        r3.push(steps=1, rpm=1790.0 - k * 1.0, cur=1.08 + k * 0.022, volt=24.0, housing=32.0 + k * 0.03, accel=0.03 + k * 0.0005, jitter=(0.3 if k % 2 == 0 else -0.3))
    an3 = r3.diag.anomaly.state("PHYSICAL")
    assert any(a.get("severity") in ("warn", "crit") and "current" in (a.get("affected_signals") or []) for a in an3["anomalies"])
    results["U3"] = "gradual_degradation_detected"

    # U4: Conflicting / benign high-speed with moderately higher current but cool & nominal voltage
    r4 = Rig(tmp_path / "u4")
    r4.push(steps=10, rpm=1500.0, cur=0.95, volt=24.0, housing=31.0, accel=0.02)
    r4.push(steps=6, rpm=2400.0, cur=1.85, volt=24.0, housing=32.5, accel=0.025)
    inv4 = r4.diag.investigation.refresh("PHYSICAL")
    assert not any(h["status"] in ("SUPPORTED", "CONFIRMED") for h in inv4["hypotheses"] if h["category"] not in ("unknown_insufficient_evidence", "multiple_concurrent_abnormalities"))
    results["U4"] = "abstained_cleanly"

    # U5: Housing temperature sensor fault (invalid reading)
    r5 = Rig(tmp_path / "u5")
    r5.push(steps=10, rpm=1800.0, cur=1.05, housing=32.0)
    r5.push(steps=5, rpm=1800.0, cur=1.05, housing=None, valid_housing=False)
    an5 = r5.diag.anomaly.state("PHYSICAL")
    inv5 = r5.diag.investigation.refresh("PHYSICAL")
    assert any("housing" in (a.get("affected_signals") or []) for a in an5["anomalies"])
    assert any(h["category"] == "temperature_sensor_issue" and h["status"] in ("SUPPORTED", "CONFIRMED") for h in inv5["hypotheses"])
    results["U5"] = "sensor_fault_identified"

    # U6: Missing RPM measurement -> recommends inspect_missing_sensors & never fakes 0 rpm
    r6 = Rig(tmp_path / "u6")
    r6.push(steps=10, rpm=1800.0, cur=1.05, housing=32.0)
    r6.push(steps=5, rpm=None, valid_rpm=False, cur=1.05, housing=32.0)
    rec6 = r6.diag.recommendation.refresh("PHYSICAL")
    assert rec6["recommendations"][0]["key"] == "inspect_missing_sensors"
    assert r6.diag.measurements("PHYSICAL")["values"]["rpm"]["source"] == M.UNAVAILABLE
    results["U6"] = "missing_rpm_honest"

    # U7: Acoustic disturbance + clipped INMP441 mic ONLY while electrical/speed/vibration stay nominal
    r7 = Rig(tmp_path / "u7")
    for idx in range(14):
        r7.push(steps=1, rpm=1800.0, cur=1.05, accel=0.02, jitter=(0.4 if idx % 2 == 0 else -0.4), observe=False)
        now = r7.clock()
        db = -42.0 if idx < 10 else -14.0
        r7.svc.bridge.values["sound_dbfs"] = {"value": db, "valid": True, "stale": False, "origin": "device_measurement", "received_unix": now}
        r7.svc.bridge.values["sound_dom_freq"] = {"value": 240.0 if idx < 10 else 640.0, "valid": True, "stale": False, "origin": "device_measurement", "received_unix": now}
        if idx >= 10:
            r7.svc.bridge.model.status["audio"] = {"clipping": True}
        r7.svc.bridge.model.history[-1]["sound_dbfs"] = db
        r7.diag.observe("PHYSICAL")
    an7 = r7.diag.anomaly.state("PHYSICAL")
    inv7 = r7.diag.investigation.refresh("PHYSICAL")
    rec7 = r7.diag.recommendation.refresh("PHYSICAL")
    assert not any(a.get("severity") in ("warn", "crit") for a in an7["anomalies"])
    assert not any(h["status"] in ("SUPPORTED", "CONFIRMED") for h in inv7["hypotheses"] if h["category"] != "unknown_insufficient_evidence")
    assert "inspect_mechanical_resistance" not in [r["key"] for r in rec7["recommendations"]]
    results["U7"] = "acoustic_disturbance_non_triggering"

    # U8: Healthy low speed 650 RPM
    r8 = Rig(tmp_path / "u8")
    r8.push(steps=15, rpm=650.0, cur=0.68, volt=24.0, housing=30.0, accel=0.015)
    assert not any(a.get("severity") in ("warn", "crit") for a in r8.diag.anomaly.state("PHYSICAL")["anomalies"])
    results["U8"] = "healthy_low_speed_clean"

    # U9: Partial recovery without healthy reference (3.0 A -> 2.1 A)
    r9 = Rig(tmp_path / "u9")
    r9.push(steps=16, rpm=1250.0, cur=3.0)
    iv9 = r9.intervention("mechanical_inspection")
    r9.push(steps=50, rpm=1550.0, cur=2.1)
    recov9 = r9.diag.recovery.evaluate("PHYSICAL", intervention_id=iv9["intervention"]["intervention_id"], force=True)
    assert recov9["overall"]["verdict"] == "PARTIAL_RECOVERY"
    results["U9"] = "partial_recovery_verified"

    # U10: False recovery attempt (demand shifted 55% -> 25% duty) -> must abstain (NOT_COMPARABLE)
    r10 = Rig(tmp_path / "u10")
    r10.push(steps=16, rpm=1300.0, cur=2.9, duty=55.0)
    iv10 = r10.intervention("mechanical_inspection")
    r10.push(steps=45, rpm=880.0, cur=1.0, duty=25.0)
    recov10 = r10.diag.recovery.evaluate("PHYSICAL", intervention_id=iv10["intervention"]["intervention_id"], force=True)
    assert recov10["overall"]["verdict"] == "NOT_COMPARABLE"
    results["U10"] = "false_recovery_abstained"

    # U11: Unfamiliar operating condition vs active reference (ref @ 1800 rpm, live @ 2550 rpm)
    r11 = Rig(tmp_path / "u11")
    r11.activate_healthy_reference()
    r11.push(steps=20, rpm=2550.0, cur=1.40, volt=24.0, housing=32.0)
    an11 = r11.diag.anomaly.state("PHYSICAL")
    pred11 = r11.diag.prediction.state("PHYSICAL", horizon_s=60)
    assert an11["reference"].get("state") == "UNFAMILIAR_OPERATING_CONDITION"
    assert an11["reference"].get("comparable") is False
    assert (
        pred11["forecasts"]["current"].get("readiness") == "UNFAMILIAR_OPERATING_CONDITIONS"
        or "differs from healthy reference" in str(pred11["forecasts"]["current"].get("limitations", []))
    )
    results["U11"] = "unfamiliar_condition_flagged"

    assert len(results) == len(UNTOUCHED_HELD_OUT_SCENARIOS)


# --------------------------------------------------------------------------- Section 7: Future Physical Data Readiness E2E
def test_section7_future_physical_record_to_evaluate_e2e(tmp_path: Path):
    """Simulate real future collection via SessionRecorder -> RecordingAudit -> Page 7 -> Page 2 -> Page 8 without real hardware."""
    rec_root = tmp_path / "sessions"
    stage_root = tmp_path / "staging"
    # The provenance shape the live backend records today: identity "unverified" (no expected-device env), but an authenticated HMAC key session for RIG-1.
    prov = {"origin": "physical_device", "device_id": "RIG-1", "handshake": True, "firmware": "3.3.0", "transport": "usb", "identity": "unverified",
            "session": {"authenticated": True, "key_provisioned": True, "sid": "5a246c175e991a46", "device_id": "RIG-1"}}
    ctx = {"device_build": {"elf": "80535b8345171848", "src": "a5ac8101bf53", "supply_profile": "20V"}, "runtime_config": {"confirmed": True, "device_version": 12},
           "supply_profile": "20V", "calibration_id": "a5ac8101bf53:cfg12"}

    rnd = random.Random(20261130)
    # Record 8 steady driven schema-v2 VERIFIED_PHYSICAL sessions via real SessionRecorder
    for idx in range(8):
        recorder = SessionRecorder(base_dir=stage_root)
        recorder.provenance_provider = lambda m: dict(prov)
        rpm_nom = 1500.0 if idx < 4 else 2400.0
        cur_nom = 1.05 if idx < 4 else 1.48
        duty_nom = 50.0 if idx < 4 else 75.0
        sid = recorder.start_session("PHYSICAL", {**ctx, "rpm": rpm_nom}, trigger="rfid_start" if idx == 0 else "operator")
        t_base = 1_800_100_000.0 + idx * 1000.0
        for row_i in range(100):
            t_u = t_base + row_i * 0.5
            r = rpm_nom + rnd.gauss(0, 8.0)
            c = cur_nom + rnd.gauss(0, 0.025)
            v = 24.0 + rnd.gauss(0, 0.04)
            recorder.record_reading({
                "t": t_u,
                "rpm": r, "rpm_valid": True,
                "current": c, "current_valid": True,
                "voltage": v, "voltage_valid": True,
                "power": v * c, "power_valid": True,
                "housing": 32.0 + row_i * 0.005, "housing_valid": True,
                "ambient": 24.5, "ambient_valid": True,
                "duty": duty_nom, "duty_valid": True,
                "vib_rms": 0.045 + rnd.gauss(0, 0.004), "vib_rms_valid": True,
                "vib_peak": 0.14 + rnd.gauss(0, 0.01),
                "vib_dom_freq": rpm_nom / 60.0,
                "vib_o1": 0.025 + rnd.gauss(0, 0.002),
                "vib_o2": 0.012,
                "vib_o3": 0.006,
                "vib_fs": 400.0,
                "sound_dbfs": (-41.0 if idx < 4 else -36.0) + rnd.gauss(0, 0.5),
                "sound_rms": 0.012,
                "sound_dom_freq": (180.0 if idx < 4 else 280.0) + rnd.gauss(0, 4.0),
                "sound_centroid": 310.0,
                "sound_valid": True,
            })
        if idx == 0:
            recorder.record_event("RFID_TAP", "INFO", json.dumps({"key_hash": "795860dc1264b03e", "action": "START", "target_rpm": 1500}))
        recorder.stop_session()
        shutil.move(str(stage_root / sid), str(rec_root / f"20261130_12000{idx}_physical"))

    # 1. Qualify via RecordingAudit
    audit = RecordingAudit(tmp_path / "manifest.json", [rec_root])
    manifest = audit.write()
    assert manifest["counts"]["VERIFIED_PHYSICAL"] == 8
    assert all(s["channels"]["schema"] == "csv_v2" and s["channels"]["has_vib_fifo"] and s["channels"]["has_acoustic"] for s in manifest["sessions"])
    assert audit.changed_since_manifest() == []

    # 2. Rig wired to those 8 VERIFIED_PHYSICAL sessions -> Qualify -> Learn -> Validate -> Compare -> Activate -> Consume -> Rollback -> Evaluate
    rig = Rig(tmp_path / "rig_future")
    rig.svc.bridge.device_id = "RIG-1"
    rig.diag.continuous = ContinuousIntelligenceEngine(rig.diag, store_path=tmp_path / "ci.json", sessions_dir=rec_root)

    st0 = rig.diag.continuous.state("PHYSICAL")
    assert st0["qualification"]["class_counts"]["VERIFIED_PHYSICAL"] == 8
    plan_ref = next(t for t in st0["calibration_plan"]["tasks"] if t["task"] == "healthy_reference")
    assert plan_ref["ready"] is True
    assert st0["calibration_plan"]["channel_coverage"]["with_vib_rms"] == 8
    assert st0["calibration_plan"]["channel_coverage"]["with_acoustic"] == 8

    ds = rig.diag.continuous.build_dataset("PHYSICAL", "bench_op", task="healthy_reference", seed=17)
    assert ds["status"] == "READY"
    assert set(ds["split_manifest"].values()) == {"train", "calibration", "validation", "holdout"}

    job = rig.diag.continuous.start_training("PHYSICAL", "bench_op", dataset_id=ds["id"], seed=17, wait=True)
    assert job["status"] == "COMPLETED"
    mid = job["model_id"]
    mdl = rig.diag.continuous._model("PHYSICAL", mid)
    assert "optional_acoustic_bins" in mdl["artifact"]["fit"]
    assert "optional_vibration_bins" in mdl["artifact"]["fit"]

    cmp = rig.diag.continuous.compare("PHYSICAL", mid, "bench_op")
    assert cmp["verdict"] == "ELIGIBLE_NO_CHAMPION"
    act = rig.diag.continuous.activate("PHYSICAL", mid, "bench_op")
    assert act["id"] == mid
    assert (rig.diag.continuous.active_reference("PHYSICAL") or {}).get("id") == mid

    # Page 2 immediately consumes active Page 7 reference on RIG-1 @ 1500 RPM + acoustic + vib_rms
    for idx in range(5):
        rig.push(steps=1, rpm=1500.0, cur=1.05, accel=0.02, observe=False)
        now = rig.clock()
        rig.svc.bridge.values["vib_rms"] = {"value": 0.045, "valid": True, "stale": False, "origin": "device_measurement", "received_unix": now}
        rig.svc.bridge.values["sound_dbfs"] = {"value": -41.0, "valid": True, "stale": False, "origin": "device_measurement", "received_unix": now}
        rig.diag.observe("PHYSICAL")
    an = rig.diag.anomaly.state("PHYSICAL")
    assert an["signals"]["current"]["model_used"] == mid
    assert an["signals"]["vib_rms"]["model_used"] == mid
    assert an["signals"]["sound_dbfs"]["model_used"] == mid

    # Page 8 learning_integrity verifies disjoint splits and reproducible artifact
    lrn_chk = rig.diag.benchmark._learning("PHYSICAL", 20260101, tmp_path / "b8", threading.Event(), {})
    assert lrn_chk["models_checked"] == 1
    assert lrn_chk["checks"][0]["split_disjoint"] is True
    assert lrn_chk["checks"][0]["artifact_reproducible"] is True
    assert lrn_chk["physical_gate"]["only_verified_eligible"] is True

    # Rollback cleanly clears back to no prior champion
    rig.diag.continuous.rollback("PHYSICAL", "bench_op", "verify rollback")
    assert rig.diag.continuous.active_reference("PHYSICAL") is None
    assert rig.writes == 0


# --------------------------------------------------------------------------- Section 9: Control-Path Independence (Mock Device Only)
def test_section9_control_path_independent_of_all_intelligence(tmp_path: Path, monkeypatch):
    """Manual START/STOP/SET_SPEED remain unblocked while intelligence engines run concurrently, flag faults, have zero models, or raise exceptions."""
    tok_raw = "tok-op-secret"
    tok_sha = hashlib.sha256(tok_raw.encode("utf-8")).hexdigest()
    monkeypatch.setenv("TORQVA_TOKENS", json.dumps([{"sha256": tok_sha, "user": "op", "role": "operator"}]))
    app = FastAPI()
    svc = SimulationService()
    auth = TokenAuth.from_env()
    H = {"Authorization": f"Bearer {tok_raw}"}

    sent_cmds: List[Any] = []

    @dataclass
    class _CmdRec:
        payload: Dict[str, Any]

        def public(self) -> Dict[str, Any]:
            return dict(self.payload)

    class _MockBridge:
        def __init__(self, inner):
            self._inner = inner

        def snapshot(self):
            snap = self._inner.snapshot()
            snap["connection"] = "CONNECTED"
            snap["handshake"] = True
            snap["origin"] = "physical_device"
            snap["device_id"] = "MOCK-RIG"
            snap["telemetry_fresh"] = True
            snap["values"] = {
                "rpm": {"value": 1500.0, "valid": True, "stale": False, "origin": "device_measurement", "received_unix": time.time()},
                "current": {"value": 1.1, "valid": True, "stale": False, "origin": "device_measurement", "received_unix": time.time()},
                "voltage": {"value": 24.0, "valid": True, "stale": False, "origin": "device_measurement", "received_unix": time.time()},
                "housing": {"value": 32.0, "valid": True, "stale": False, "origin": "device_measurement", "received_unix": time.time()},
                "duty": {"value": 40.0, "valid": True, "stale": False, "origin": "commanded", "received_unix": time.time()},
            }
            return snap

        def __getattr__(self, name):
            return getattr(self._inner, name)

        def request_command(self, action: str, params: Dict[str, Any], user: str, role: Any):
            sent_cmds.append((action, params))
            return _CmdRec({"seq": len(sent_cmds), "action": action, "params": params, "state": "ACKED", "user": user})

    svc.bridge = _MockBridge(svc.bridge)
    app.include_router(create_router(svc, auth))
    client = TestClient(app, raise_server_exceptions=False)

    # 1. Inject intelligence engine exception + zero learned Page 7 models
    diag = svc.diagnostics
    if diag is not None:
        monkeypatch.setattr(diag.anomaly, "state", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("injected p2 fault")))
        monkeypatch.setattr(diag.prediction, "state", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("injected p3 fault")))

    # 2. Fire concurrent background intelligence/Copilot/Twin HTTP requests while issuing direct manual START/SPEED/STOP
    def _bg_read(ep: str) -> int:
        return client.get(ep, headers=H).status_code

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        bg_futs = [
            ex.submit(_bg_read, "/api/torqva/recommendations/state?mode=PHYSICAL"),
            ex.submit(_bg_read, "/api/torqva/investigation/state?mode=PHYSICAL"),
            ex.submit(_bg_read, "/api/torqva/recovery/state?mode=PHYSICAL"),
            ex.submit(_bg_read, "/api/torqva/continuous/state?mode=PHYSICAL"),
            ex.submit(_bg_read, "/api/torqva/evaluation/state?mode=PHYSICAL"),
            ex.submit(_bg_read, "/api/torqva/device/status"),
        ]
        # Manual START (PWM 40%), SET_SPEED (1500 RPM), and STOP must succeed immediately without intelligence gates
        r_start = client.post("/api/torqva/device/commands", headers=H, json={"action": "START", "duty_pct": 40.0})
        r_speed = client.post("/api/torqva/device/commands", headers=H, json={"action": "SET_SPEED", "target_rpm": 1500.0})
        r_stop = client.post("/api/torqva/device/commands", headers=H, json={"action": "STOP"})
        for f in bg_futs:
            f.result(timeout=15)

    assert r_start.status_code == 200, r_start.text
    assert r_speed.status_code == 200, r_speed.text
    assert r_stop.status_code == 200, r_stop.text
    assert [c[0] for c in sent_cmds] == ["START", "SET_SPEED", "STOP"]

    # Verify zero intelligence/copilot calls issue commands after clearing sent_cmds
    sent_cmds.clear()
    client.post("/api/torqva/copilot/chat", headers=H, json={"mode": "PHYSICAL", "page": "workflow", "question": "What is condition?", "use_model": False})
    client.get("/api/torqva/diagnostics/overview?mode=PHYSICAL", headers=H)
    assert sent_cmds == []
