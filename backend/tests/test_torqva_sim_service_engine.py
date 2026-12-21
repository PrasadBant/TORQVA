"""Physics Engine V2 wired into the live SimulationService and the /simulation/* API (strictly SIMULATED).

Covers: the backend clock (run, pause, single step, reset) and that the rate never changes the data; operator drive through the simulated
device's firmware-mirroring validator; scheduled faults; the ground-truth channel kept out of every measurement view; the scenario library
(templates, save, duplicate, delete, import, export, run); background jobs; role checks; and that nothing reaches the physical bridge.
"""
from __future__ import annotations

import hashlib
import sys
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from torqva.access.auth import TokenAuth
from torqva.analysis.lab import window_hash
from torqva.api.routes import create_router
from torqva.api.simulation_routes import create_simulation_router
from torqva.service import SimulationService
from torqva.simulation.experiments import TEMPLATES, run_scenario

P = "/api/torqva"
H = lambda t: {"Authorization": f"Bearer {t}"}
TOKENS = [
    {"sha256": hashlib.sha256(b"v").hexdigest(), "user": "vera", "role": "viewer"},
    {"sha256": hashlib.sha256(b"o").hexdigest(), "user": "olga", "role": "operator"},
]


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    import os
    os.environ["TORQVA_SIM_DATASETS_DIR"] = str(tmp_path_factory.mktemp("simds"))
    svc = SimulationService()
    os.environ.pop("TORQVA_SIM_DATASETS_DIR", None)
    calls = []
    svc.bridge.request_command = lambda *a, **k: calls.append((a, k))      # any call would be an isolation breach
    auth = TokenAuth(TOKENS)
    app = FastAPI()
    app.include_router(create_simulation_router(svc, auth))
    app.include_router(create_router(svc, auth))
    yield svc, TestClient(app), calls
    svc.clock.shutdown()


def _short(template_id: str, duration: int = 40) -> dict:
    sc = dict(TEMPLATES[template_id])
    sc = {**sc, "duration_s": duration}
    sc["stages"] = [s for s in sc.get("stages", []) if s.get("at_s", 0) < duration]
    sc["faults"] = [f for f in sc.get("faults", []) if f.get("start_s", 0) < duration]
    return sc


def _run_live(svc, sc, mode: str):
    svc.load_scenario(sc)
    if mode == "step":
        while svc.clock.step(1):
            pass
    elif mode == "burst":
        while svc.clock.step(7):
            pass
    else:                                   # the background clock at a given rate
        svc.clock.run(float(mode))
        deadline = time.monotonic() + 60
        while svc.clock.status()["state"] == "RUNNING" and time.monotonic() < deadline:
            time.sleep(0.02)
    return list(svc.orch.buf)


def test_engine_info_labels_every_parameter_and_lists_the_catalogues(env):
    svc, client, calls = env
    r = client.get(f"{P}/simulation/engine", headers=H("v"))
    assert r.status_code == 200
    body = r.json()
    assert body["provenance"] == "SIMULATED" and body["calibrated_to_physical_rig"] is False
    assert len(body["templates"]) == 13
    assert {"rotor_imbalance", "bearing_degradation", "sensor_dropout", "packet_loss", "device_disconnect"} <= {f["kind"] for f in body["fault_catalogue"]}
    assert all(p["provenance"] in ("FITTED", "ASSUMED", "CONFIGURABLE", "REPO_DEFAULT", "FIRMWARE_DERIVED") for p in body["parameters"])
    assert {"electrical", "thermal"} <= {e["name"] for e in body["equations"]}


def test_clock_rate_and_grouping_never_change_the_data(env):
    svc, client, calls = env
    sc = _short("rotor_imbalance", 30)
    hashes = {m: window_hash(_run_live(svc, sc, m)) for m in ("step", "burst", "10", "0")}
    assert len(set(hashes.values())) == 1, hashes


def test_live_run_matches_the_headless_runner_when_nothing_intervenes(env):
    svc, client, calls = env
    sc = _short("healthy_baseline", 30)
    live = _run_live(svc, sc, "burst")
    headless = run_scenario(sc)
    assert [round(w.rpm, 6) for w in live] == [round(r["rpm"], 6) for r in headless["windows"]]


def test_clock_api_run_pause_step_reset_and_roles(env):
    svc, client, calls = env
    assert client.post(f"{P}/simulation/scenarios/healthy_baseline/run", headers=H("o")).status_code == 200
    assert client.post(f"{P}/simulation/clock", json={"action": "run", "rate": 50}, headers=H("v")).status_code == 403
    st = client.post(f"{P}/simulation/clock", json={"action": "step", "steps": 3}, headers=H("o")).json()["clock"]
    assert st["state"] == "PAUSED" and st["t"] == pytest.approx(3.0)
    assert client.post(f"{P}/simulation/clock", json={"action": "run", "rate": 50}, headers=H("o")).json()["clock"]["state"] == "RUNNING"
    time.sleep(0.5)
    st = client.post(f"{P}/simulation/clock", json={"action": "pause"}, headers=H("o")).json()["clock"]
    assert st["state"] == "PAUSED" and st["t"] > 3.0
    st = client.post(f"{P}/simulation/clock", json={"action": "reset"}, headers=H("o")).json()["clock"]
    assert st["t"] == pytest.approx(0.0) and st["steps_total"] == 0
    assert client.post(f"{P}/simulation/clock", json={"action": "warp"}, headers=H("o")).status_code == 422


def test_operator_drive_goes_through_the_simulated_device_and_keeps_requested_and_actual_apart(env):
    svc, client, calls = env
    client.post(f"{P}/simulation/scenarios/startup_shutdown/run", headers=H("o"))
    assert client.post(f"{P}/simulation/drive", json={"command": "SET_PWM", "duty_pct": 40}, headers=H("v")).status_code == 403
    r = client.post(f"{P}/simulation/drive", json={"command": "SET_RAMP", "ramp_up": 20, "ramp_down": 40}, headers=H("o"))
    assert r.status_code == 200 and r.json()["ack"]["status"] in ("ACCEPTED", "COMPLETED"), r.json()
    r = client.post(f"{P}/simulation/drive", json={"command": "START", "duty_pct": 40}, headers=H("o"))
    assert r.json()["ack"]["status"] in ("ACCEPTED", "COMPLETED"), r.json()
    svc.clock.step(1)
    d = svc.state()["drive"]
    assert d["requested_duty"] == pytest.approx(40) and d["applied_duty"] < 40          # ramp-limited: no instant jump
    svc.clock.step(5)
    w = svc.state()["last_window"]
    assert w["rpm"] > 0
    bad = client.post(f"{P}/simulation/drive", json={"command": "SET_PWM", "duty_pct": 140}, headers=H("o"))
    assert bad.status_code == 422
    r = client.post(f"{P}/simulation/drive", json={"command": "STOP"}, headers=H("o"))
    assert r.json()["ack"]["status"] in ("ACCEPTED", "COMPLETED")
    svc.clock.step(1)
    assert svc.state()["drive"]["mode"] == "IDLE"
    assert calls == []


def test_drive_and_stage_commands_share_one_sequence_with_the_orchestrator_heartbeat(env):
    svc, client, calls = env
    client.post(f"{P}/simulation/scenarios/speed_sweep/run", headers=H("o"))
    for _ in range(5):
        svc.clock.step(3)
        r = client.post(f"{P}/simulation/drive", json={"command": "SET_SPEED", "rpm": 1500}, headers=H("o")).json()
        assert r["ack"]["reason"] != "OUT_OF_SEQUENCE", r
    rejected = [rec for rec in svc.orch.disp.records.values() if rec.reason == "OUT_OF_SEQUENCE"]
    assert rejected == []


def test_scheduled_faults_and_ground_truth_stay_out_of_measurements(env):
    svc, client, calls = env
    client.post(f"{P}/simulation/scenarios/healthy_baseline/run", headers=H("o"))
    svc.clock.step(5)
    r = client.post(f"{P}/simulation/faults", json={"kind": "rotor_imbalance", "severity": 0.6}, headers=H("o"))
    assert r.status_code == 200, r.text
    fid = r.json()["id"]
    assert client.post(f"{P}/simulation/faults", json={"kind": "warp_core_breach", "severity": 0.6}, headers=H("o")).status_code == 422
    svc.clock.step(5)
    st = svc.state()
    assert any(f["id"] == fid for f in st["faults"])
    gt = st["ground_truth"]
    assert gt["hidden_from_ai"] is True and any(a["kind"] == "rotor_imbalance" for a in gt["active_faults"])
    for forbidden in ("active_faults", "load_torque_nm", "hypothesis", "fault"):
        assert forbidden not in st["last_window"]
        assert all(forbidden not in row for row in svc.telemetry(10))
    rows = client.get(f"{P}/simulation/ground-truth?last=5", headers=H("v")).json()
    assert rows["label"] == "Ground truth (hidden from AI)" and len(rows["rows"]) == 5
    assert client.delete(f"{P}/simulation/faults/{fid}", headers=H("o")).status_code == 200
    assert client.delete(f"{P}/simulation/faults/nope", headers=H("o")).status_code == 404


def test_samples_endpoint_serves_bounded_high_rate_data(env):
    svc, client, calls = env
    client.post(f"{P}/simulation/scenarios/healthy_baseline/run", headers=H("o"))
    svc.clock.step(12)
    s = client.get(f"{P}/simulation/samples?sensor=adxl345", headers=H("v")).json()["samples"]["adxl345"]
    assert s is not None
    assert client.get(f"{P}/simulation/samples?sensor=lidar", headers=H("v")).status_code == 422


def test_scenario_library_save_duplicate_export_import_delete_run(env):
    svc, client, calls = env
    lib = client.get(f"{P}/simulation/scenarios", headers=H("v")).json()
    assert len(lib["templates"]) == 13
    tpl = client.get(f"{P}/simulation/scenarios/thermal_response/export", headers=H("v")).json()
    tpl["name"] = "My thermal run"
    saved = client.post(f"{P}/simulation/scenarios", json=tpl, headers=H("o")).json()["scenario"]
    assert saved["id"].startswith("SC-") and saved["name"] == "My thermal run"
    dup = client.post(f"{P}/simulation/scenarios/{saved['id']}/duplicate", headers=H("o")).json()["scenario"]
    assert dup["id"] != saved["id"]
    exported = client.get(f"{P}/simulation/scenarios/{dup['id']}/export", headers=H("v")).json()
    imported = client.post(f"{P}/simulation/scenarios/import", json=exported, headers=H("o")).json()["scenario"]
    assert imported["id"] not in (saved["id"], dup["id"])
    assert client.post(f"{P}/simulation/scenarios", json={**tpl, "duration_s": -5}, headers=H("o")).status_code == 422
    assert client.delete(f"{P}/simulation/scenarios/thermal_response", headers=H("o")).status_code == 422
    assert client.delete(f"{P}/simulation/scenarios/{dup['id']}", headers=H("o")).status_code == 200
    ids = {s["id"] for s in client.get(f"{P}/simulation/scenarios", headers=H("v")).json()["saved"]}
    assert dup["id"] not in ids and saved["id"] in ids
    assert client.post(f"{P}/simulation/scenarios/{saved['id']}/run", headers=H("o")).status_code == 200
    assert client.post(f"{P}/simulation/scenarios/{saved['id']}/run", headers=H("v")).status_code == 403


def test_jobs_run_in_the_background_and_can_be_cancelled(env):
    svc, client, calls = env
    assert client.post(f"{P}/simulation/jobs", json={"kind": "dataset", "spec": {}}, headers=H("v")).status_code == 403
    spec = {"n_experiments": 400, "duration_s": 60}
    r = client.post(f"{P}/simulation/jobs", json={"kind": "dataset", "spec": spec}, headers=H("o"))
    assert r.status_code == 200, r.text
    jid = r.json()["job_id"]
    c = client.post(f"{P}/simulation/jobs/{jid}/cancel", headers=H("o")).json()
    assert c["cancel_requested"] in (True, False)
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        j = client.get(f"{P}/simulation/jobs/{jid}", headers=H("v")).json()["job"]
        if j["status"] in ("CANCELLED", "DONE", "FAILED"):
            break
        time.sleep(0.1)
    assert j["status"] == "CANCELLED", j
    assert client.get(f"{P}/simulation/jobs/nope", headers=H("v")).status_code == 404


def test_dataset_job_exports_and_rejects_path_tricks(env):
    svc, client, calls = env
    spec = {"n_experiments": 4, "duration_s": 60}
    jid = client.post(f"{P}/simulation/jobs", json={"kind": "dataset", "spec": spec}, headers=H("o")).json()["job_id"]
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        j = client.get(f"{P}/simulation/jobs/{jid}", headers=H("v")).json()["job"]
        if j["status"] in ("DONE", "FAILED", "CANCELLED"):
            break
        time.sleep(0.2)
    assert j["status"] == "DONE", j
    ds = client.get(f"{P}/simulation/datasets", headers=H("v")).json()["datasets"]
    assert ds
    did = ds[0]["id"]
    for fmt in ("csv", "json", "zip"):
        r = client.get(f"{P}/simulation/datasets/{did}/export?format={fmt}", headers=H("v"))
        assert r.status_code == 200 and r.headers["x-torqva-provenance"] == "SIMULATED"
    assert client.get(f"{P}/simulation/datasets/..%2F..%2Fdata/export", headers=H("v")).status_code in (404, 422)
    assert client.get(f"{P}/simulation/datasets/{did}/export?format=exe", headers=H("v")).status_code == 422


def _finish(client, jid, timeout=240):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        j = client.get(f"{P}/simulation/jobs/{jid}", headers=H("v")).json()["job"]
        if j["status"] in ("DONE", "FAILED", "CANCELLED"):
            return j
        time.sleep(0.2)
    raise AssertionError(f"job {jid} did not finish")


def test_the_engineering_lab_job_bodies_are_accepted_and_produce_results(env):
    """The exact bodies frontend/src/pages/simulation/engineLab.jsx JobForm sends (pinned by torqva_sim_engine.test.jsx), against the real backend."""
    svc, client, calls = env
    saved = client.post(f"{P}/simulation/scenarios", json={**_short("healthy_baseline", 60), "name": "lab sweep base"}, headers=H("o")).json()
    sid = saved["scenario"]["id"]
    bodies = [
        {"kind": "sweep", "spec": {"base": "tpl_healthy_baseline", "parameter": "initial.load_torque_nm", "values": [0, 0.02], "seeds": [1], "duration_s": 60}},
        {"kind": "sweep", "spec": {"base": sid, "parameter": "stages[0].rpm", "values": [900, 1500], "seeds": [1], "duration_s": 60}},     # a saved scenario
        {"kind": "dataset", "spec": {"n_experiments": 5, "duration_s": 60, "base_seed": 11}},
    ]
    done = []
    for b in bodies:
        r = client.post(f"{P}/simulation/jobs", json=b, headers=H("o"))
        assert r.status_code == 200, r.text
        j = _finish(client, r.json()["job_id"])
        assert j["status"] == "DONE" and j.get("result"), j
        done.append(j)
    assert all("result" not in j for j in client.get(f"{P}/simulation/jobs", headers=H("v")).json()["jobs"])   # the list stays light
    sweep = done[0]["result"]
    assert sweep["schema"] == "torqva.sim.sweep/1" and [x["value"] for x in sweep["results"]] == [0, 0.02]
    assert sweep["results"][0]["metrics"]["rpm"]["mean"] is not None
    did = done[2]["result"]["dataset_id"]
    assert did in [d["id"] for d in client.get(f"{P}/simulation/datasets", headers=H("v")).json()["datasets"]]
    r = client.post(f"{P}/simulation/jobs", json={"kind": "evaluation", "spec": {"dataset_id": did, "mode": "as_deployed"}}, headers=H("o"))
    assert r.status_code == 200, r.text
    ev = _finish(client, r.json()["job_id"], timeout=600)
    assert ev["status"] == "DONE", ev
    res = ev["result"]
    assert res["provenance"] == "SIMULATED" and set(res["results"]) == {"as_deployed"}
    assert {"window_level", "event_level", "detection_latency_s", "classification", "recovery", "n_experiments_by_class", "forecast"} <= set(res["results"]["as_deployed"])
    assert "all" in res["results"]["as_deployed"]["forecast"]["groups"]          # the shape EvaluationView in engineLab.jsx reads


def test_a_run_without_a_scenario_stops_at_the_cap_so_its_history_is_bounded(env, monkeypatch):
    svc, client, calls = env
    svc.start(None, 0.5, None, 3, 1500, 9999)
    monkeypatch.setattr(svc, "MAX_RUN_S", 20)
    assert svc.step(50) == 20 and svc.orch.now == 20
    assert svc.step(5) == 0                                   # the clock pauses itself when a step runs nothing
    assert len(svc.orch.buf) <= 20 and len(svc.orch.dev.windows) <= 20


def test_the_copilot_context_never_carries_simulation_ground_truth(env):
    """/status carries a ground-truth block for the experimenter; the Copilot (an AI) must never see it, nor the injected fault's label."""
    import json
    from torqva.intelligence import copilot as C
    svc, client, calls = env
    sc = {**TEMPLATES["rotor_imbalance"], "duration_s": 90, "stages": [{"at_s": 0, "command": "SET_SPEED", "rpm": 1500}],
          "faults": [{"kind": "rotor_imbalance", "severity": 0.8, "start_s": 10, "ramp_s": 5}]}
    svc.load_scenario(sc)
    svc.step(60)
    assert svc.state()["ground_truth"]["active_faults"]                          # the hidden channel does hold the truth
    for page in ("overview", "live", "twin", "workflow", "diagnostics", "tests", "lab", "evaluation"):
        ctx, _ = C.build_context(svc.diagnostics, "SIMULATION", page, ["measurements", "evidence"])
        assert ctx.get("measurements"), page                                   # the context is real, not empty
        text = json.dumps(ctx, default=str)
        for leak in ("hidden_from_ai", "ground_truth", "rpm_true", "active_faults", "load_torque_nm", "rotor_imbalance"):
            assert leak not in text, (page, leak)


def test_a_step_scheduled_for_an_earlier_run_never_advances_a_newly_loaded_one(env):
    svc, client, calls = env
    svc.load_scenario(_short("healthy_baseline", 60))
    stale = svc.clock.generation
    svc.load_scenario(_short("healthy_baseline", 60))                # a reload between the clock's scheduling and its step
    assert svc.step(5, generation=stale) == 0 and svc.orch.now == 0
    assert svc.step(5, generation=svc.clock.generation) == 5


def test_nothing_reached_the_physical_bridge(env):
    svc, client, calls = env
    assert calls == []
    assert svc.bridge.snapshot().get("connection") in (None, "DISCONNECTED", "IDLE", "NOT_CONNECTED") or not svc.bridge.snapshot().get("handshake")
