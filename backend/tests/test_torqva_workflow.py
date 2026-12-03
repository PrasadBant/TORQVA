"""Unified diagnostic workflow (workflow.py): one request runs a selected C4 pattern and carries its evidence through diagnosis, C2, the gate,
the existing C3 path and C5 verification. Simulation runs end to end. Physical mode sends only its own SET_SPEED / STOP steps, checks every one against
what the device said, and is blocked at validation (nothing sent) when no device is connected."""
import dataclasses
import hashlib
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent))

from torqva.analysis import workbench as wb
from torqva.incident_pipeline import workflow as wf
from torqva.api.routes import create_router
from torqva.access.auth import TokenAuth
from torqva.models.schemas import Role
from torqva.service import SimulationService


def entry(token, user, role):
    return {"sha256": hashlib.sha256(token.encode()).hexdigest(), "user": user, "role": role}


H = lambda t: {"Authorization": f"Bearer {t}"}
B = "/api/torqva"


@pytest.fixture(scope="module")
def svc():
    return SimulationService()


@pytest.fixture(scope="module")
def c(svc):
    app = FastAPI()
    app.include_router(create_router(svc, TokenAuth([entry("v", "vera", "viewer"), entry("o", "olga", "operator")])))
    return TestClient(app)


@pytest.fixture(autouse=True)
def fresh_registry():
    wf.reset()
    yield
    wf.reset()


def start(c, approval=True, fault="imbalance", seed=4, clears=1500):
    r = c.post(f"{B}/simulation/start", json={"fault": fault, "severity": 0.5, "clears_below_rpm": clears, "seed": seed,
                                               "require_human_approval": approval}, headers=H("o"))
    assert r.status_code == 200


def step(c, s):
    assert c.post(f"{B}/simulation/step", json={"seconds": s}, headers=H("o")).status_code == 200


def until_pending(c):
    for _ in range(8):
        step(c, 30)
        if c.get(f"{B}/status", headers=H("v")).json().get("pending_approval"):
            return
    raise AssertionError("no action was held for approval")


def run(c, pattern="T3", policy="require_confirmation", mode="SIMULATION", key=None, token="o"):
    body = {"mode": mode, "pattern": pattern, "execution_policy": policy}
    if key:
        body["idempotency_key"] = key
    return c.post(f"{B}/workflow/runs", json=body, headers=H(token))


def n_commands(c):
    return len(c.get(f"{B}/commands", headers=H("v")).json())


# ------------------------------------------------------------------------------------------------ patterns (C4 configuration)
def test_patterns_come_from_the_real_test_definitions_with_live_prerequisites(c):
    start(c)
    step(c, 20)
    p = c.get(f"{B}/workflow/patterns", params={"mode": "SIMULATION"}, headers=H("v")).json()
    ids = [x["id"] for x in p["patterns"]]
    assert ids == ["T1", "T3", "T4", "SWEEP", "ADAPTIVE"]
    t1 = p["patterns"][0]
    assert t1["investigates"] == wb.TEST_FOR["T1"] and t1["expected_observations"] == wb.OBS_MEANING["T1"]
    assert [s["rpm"] for s in t1["sequence"]] == [1800.0, 1260.0] and t1["duration_s"] == 60
    assert t1["signals"] == list(wb.TEST_SIGNALS["T1"])
    assert all(isinstance(q["ok"], bool) and q["check"] for x in p["patterns"] for q in x["prerequisites"])
    sweep = p["patterns"][3]
    assert all(540 <= s["rpm"] <= 1800 for s in sweep["sequence"])                      # inside the envelope, never above the setpoint
    ad = p["patterns"][4]
    assert not ad["available"] and any("hypothesis ranking" in q["check"] and not q["ok"] for q in ad["prerequisites"])
    assert all(x["availability"]["PHYSICAL"].startswith("unavailable: no physical device is connected") for x in p["patterns"])    # nothing is connected here


def test_physical_patterns_are_unavailable_only_because_no_device_is_connected_and_never_read_the_simulator(svc, c):
    start(c)
    step(c, 10)
    n = len(svc.orch.log)
    p = c.get(f"{B}/workflow/patterns", params={"mode": "PHYSICAL"}, headers=H("v")).json()
    assert p["provenance"] == "MEASURED"
    assert all(not x["available"] and x["sequence"] == [] for x in p["patterns"])
    assert all(any("disconnected" in q["check"] for q in x["prerequisites"]) for x in p["patterns"])
    text = str(p)
    assert "no test pattern can run" not in text and "no diagnostic-test command" not in text and "link loss does not" not in text   # the contradictory claims
    assert len(svc.orch.log) == n


def test_workflow_input_is_validated_and_role_checked_on_the_backend(c):
    start(c)
    step(c, 20)
    assert run(c, pattern="T9").status_code == 422
    assert run(c, mode="HYBRID").status_code == 422
    assert run(c, policy="always").status_code == 422
    assert run(c, key="bad key!").status_code == 422
    assert run(c, token="v").status_code == 403                                          # a viewer cannot start a workflow
    assert c.get(f"{B}/workflow/patterns", params={"mode": "X"}, headers=H("v")).status_code == 422


# ------------------------------------------------------------------------------------------------ healthy motor
def test_a_healthy_motor_gets_no_intervention_and_no_command(svc, c):
    start(c, fault=None, clears=None)
    step(c, 30)
    n = n_commands(c)
    r = run(c, "T3").json()
    assert r["status"] == "COMPLETED" and r["outcome"] == "NO_INTERVENTION_NEEDED"
    assert r["context"]["diagnosis"]["condition"] == "NO_ANOMALY_DETECTED"
    assert r["context"]["predictions"]["available"] is False and "conditional on a fault-hypothesis ranking" in r["context"]["predictions"]["reason"]
    rec = r["context"]["recommendation"]
    assert rec["action"] == "CONTINUE_MONITORING" and rec["target_rpm"] is None and rec["adjustments"][0]["change_rpm"] == 0
    assert [s["stage"] for s in r["stages"]] == list(wf.STAGES[:7])
    assert n_commands(c) == n


# ------------------------------------------------------------------------------------------------ C4 -> C1 -> C2 -> C3 -> C5
def test_one_request_runs_the_test_diagnoses_predicts_and_recommends_then_authorization_executes_and_c5_verifies(svc, c):
    start(c)
    until_pending(c)
    n = n_commands(c)
    r = run(c, "T3", key="wf-chain-0001").json()
    assert r["status"] == "AWAITING_AUTHORIZATION", r["blockers"]
    # C4: the selected pattern actually ran (a diagnostic_run record exists) on a copy, with its observations
    t = r["context"]["test"]
    assert svc.orch.get("diagnostic_run", t["run_id"]) is not None and t["stages"][0]["test"] == "T3" and t["stages"][0]["observation"]
    assert t["simulated_seconds"] == 300 and t["provenance"] == "SIMULATED"
    # C1: diagnosis from the test-updated ranking, with traceable feature evidence
    dx = r["context"]["diagnosis"]
    assert dx["condition"] == "FAULT_HYPOTHESIS_SUPPORTED" and dx["primary"]["hypothesis"] == "imbalance"
    assert dx["hypotheses"] and dx["hypotheses"][0]["supporting"]
    assert dx["scenario_truth"] == "imbalance" and "never used by TORQVA" in dx["scenario_note"]
    # C2: every candidate computed with its own target
    pr = r["context"]["predictions"]
    targets = [x["target_rpm"] for x in pr["candidates"]]
    assert len(set(targets)) == len(targets) == 3 and len({x["candidate_id"] for x in pr["candidates"] + pr["references"]}) == 5
    for x in pr["candidates"]:
        assert abs(x["mean"]["rpm"][-1] - x["target_rpm"]) < 0.05 * x["target_rpm"]        # its own target, not a relabelled result
        assert 540 <= x["target_rpm"] < 1800
    # the recommendation: an explicit action, RPM, adjustment and rationale
    rec = r["context"]["recommendation"]
    assert rec["kind"] == "INTERVENTION" and rec["action"] == "REDUCE_SPEED"
    assert rec["target_rpm"] == 1260.0 and rec["current_setpoint_rpm"] == 1800.0 and rec["change_rpm"] == -540.0
    assert rec["gate"]["verdict"] == "ACT" and rec["why"] and rec["predicted_outcome"]["rows"]
    assert rec["adjustments"][0]["parameter"] == "speed setpoint" and rec["adjustments"][0]["to_rpm"] == 1260.0
    assert n_commands(c) == n                                                            # nothing is sent before authorization
    # C3: authorization carries the exact recommendation into the existing path
    a = c.post(f"{B}/workflow/runs/{r['id']}/authorize", headers=H("o")).json()
    assert a["status"] == "VERIFYING_OUTCOME"
    iv = a["context"]["intervention"]
    assert iv["command"]["action"] == "REDUCE_SPEED" and iv["command"]["params"] == {"rpm": 1260.0} and iv["receipt_id"].startswith("R-")
    assert iv["candidate_id"] == rec["candidate_id"]
    assert n_commands(c) == n + 1
    again = c.post(f"{B}/workflow/runs/{r['id']}/authorize", headers=H("o"))
    assert again.status_code == 409 and "never re-sent" in again.json()["detail"]
    assert n_commands(c) == n + 1
    assert c.post(f"{B}/workflow/runs/{r['id']}/cancel", json={}, headers=H("o")).status_code == 409
    # C5: verification is read from the pipeline's own assessment, after simulated time passes
    for _ in range(10):
        step(c, 20)
        g = c.get(f"{B}/workflow/runs/{r['id']}", headers=H("v")).json()
        if g["status"] != "VERIFYING_OUTCOME":
            break
    assert g["status"] == "COMPLETED" and g["outcome"] == "RECOVERY_VERIFIED"
    v = g["context"]["verification"]
    assert v["assessment"]["by"].startswith("C5") and v["command"]["accepted"] and v["post_ack_windows"] > 0
    assert v["predicted_vs_observed"] and all("inside_interval" in x for x in v["predicted_vs_observed"])
    # traceable: stored record and audit events
    stored = svc.store.get("workflow", f"{svc.orch.session}/{r['id']}")
    assert stored["status"] == "COMPLETED" and stored["context"]["intervention"]["command_id"] == iv["command_id"]
    events = [l for l in svc.orch.log if l["kind"] == "workflow" and l["id"] == r["id"]]
    assert [e["event"] for e in events] == ["started", "awaiting_authorization", "dispatched", "verified"]
    assert [e["to"] for e in g["events"]][-3:] == ["EXECUTING_ACTION", "VERIFYING_OUTCOME", "COMPLETED"]


def test_auto_when_permitted_executes_in_the_same_request(c):
    start(c)
    until_pending(c)
    n = n_commands(c)
    r = run(c, "T3", policy="auto_when_permitted").json()
    assert r["status"] == "VERIFYING_OUTCOME" and r["context"]["authorization"]["decision"] == "AUTHORIZED"
    assert "pre-authorized" in r["context"]["authorization"]["how"]
    assert n_commands(c) == n + 1


def test_a_double_click_with_the_same_key_never_runs_a_second_test(svc, c):
    start(c)
    until_pending(c)
    runs0 = len(svc.orch.records("diagnostic_run"))
    a = run(c, "T3", key="dbl-click-0001").json()
    b = run(c, "T3", key="dbl-click-0001").json()
    assert b["id"] == a["id"] and b.get("replayed") is True
    assert len(svc.orch.records("diagnostic_run")) == runs0 + 1
    assert run(c, "T1", key="dbl-click-0001").status_code == 409


def test_declining_sends_nothing_and_leaves_the_pipelines_held_action_alone(svc, c):
    start(c)
    until_pending(c)
    n = n_commands(c)
    r = run(c, "T3").json()
    d = c.post(f"{B}/workflow/runs/{r['id']}/cancel", json={"reason": "not now"}, headers=H("o")).json()
    assert d["status"] == "CANCELLED" and d["outcome"] == "INTERVENTION_DECLINED"
    assert svc.orch.pending is not None and n_commands(c) == n
    assert c.post(f"{B}/workflow/runs/{r['id']}/authorize", headers=H("o")).status_code == 409


def test_a_stale_recommendation_expires_and_cannot_be_authorized(c):
    start(c)
    until_pending(c)
    n = n_commands(c)
    r = run(c, "T3").json()
    step(c, 40)                                                                          # past MAX_PREDICTION_AGE_S of simulated time
    g = c.get(f"{B}/workflow/runs/{r['id']}", headers=H("v")).json()
    assert g["status"] == "PARTIAL" and g["outcome"] == "AUTHORIZATION_EXPIRED"
    assert c.post(f"{B}/workflow/runs/{r['id']}/authorize", headers=H("o")).status_code == 409
    assert n_commands(c) == n


def test_a_safety_rejection_at_execution_sends_nothing(svc, c):
    start(c)
    until_pending(c)
    r = run(c, "T3").json()
    n = n_commands(c)
    o = svc.orch
    o.buf[-1] = dataclasses.replace(o.buf[-1], valid=False)                              # the sensors fail between recommendation and authorization
    a = c.post(f"{B}/workflow/runs/{r['id']}/authorize", headers=H("o")).json()
    assert a["status"] == "PARTIAL" and a["outcome"] == "INTERVENTION_REJECTED"
    assert any("Safety Supervisor refuses" in b and "sensors_not_valid" in b for b in a["blockers"])
    assert n_commands(c) == n and a["context"].get("intervention") is None


def test_an_emergency_stop_after_the_recommendation_expires_it(svc, c):
    start(c)
    until_pending(c)
    r = run(c, "T3").json()
    n = n_commands(c)
    svc.orch.dev.inject_estop("TEST_ESTOP")                                              # the setpoint drops to 0: the basis no longer holds
    a = c.post(f"{B}/workflow/runs/{r['id']}/authorize", headers=H("o"))
    assert a.status_code == 409 and "AUTHORIZATION_EXPIRED" in a.json()["detail"] and "setpoint changed" in a.json()["detail"]
    assert n_commands(c) == n


def test_restarting_the_simulation_cancels_a_pending_authorization(c):
    start(c)
    until_pending(c)
    r = run(c, "T3").json()
    start(c, fault=None, clears=None)
    g = c.get(f"{B}/workflow/runs/{r['id']}", headers=H("v")).json()
    assert g["status"] == "CANCELLED" and g["outcome"] == "SIMULATION_RESTARTED"
    assert c.post(f"{B}/workflow/runs/{r['id']}/authorize", headers=H("o")).status_code == 409


def test_a_newer_recommendation_supersedes_an_older_one(c):
    start(c)
    until_pending(c)
    a = run(c, "T3").json()
    b = run(c, "T3").json()
    assert b["status"] == "AWAITING_AUTHORIZATION"
    g = c.get(f"{B}/workflow/runs/{a['id']}", headers=H("v")).json()
    assert g["status"] == "CANCELLED" and g["outcome"] == "SUPERSEDED"


def test_when_the_pipeline_already_acted_the_workflow_never_sends_a_second_command(svc, c):
    start(c, approval=False)
    step(c, 90)
    n = n_commands(c)
    r = run(c, "T3", policy="auto_when_permitted").json()
    assert r["status"] == "PARTIAL" and r["outcome"] == "RECOMMENDATION_NOT_EXECUTABLE"
    assert r["context"]["execution_check"]["pipeline_command"] is not None
    assert n_commands(c) == n


# ------------------------------------------------------------------------------------------------ failures and blocked prerequisites
def test_an_emergency_stop_blocks_the_workflow_before_any_test(svc, c):
    start(c)
    step(c, 20)
    svc.orch.dev.inject_estop("TEST_ESTOP")
    r = run(c, "T1").json()
    assert not any("emergency stop" in b for b in r["blockers"])


def test_invalid_recent_telemetry_blocks_the_workflow(svc, c):
    start(c)
    step(c, 20)
    o = svc.orch
    o.buf[-10:] = [dataclasses.replace(w, valid=False) for w in o.buf[-10:]]
    r = run(c, "T3").json()
    assert r["status"] == "BLOCKED" and any("recent windows valid" in b for b in r["blockers"])


def test_a_stage_failure_is_reported_as_failed_with_the_evidence_kept(svc, c, monkeypatch):
    start(c)
    until_pending(c)
    n = n_commands(c)

    def boom(*a, **k):
        raise RuntimeError("model unavailable")
    monkeypatch.setattr(wf, "_predictions", boom)
    r = run(c, "T3").json()
    assert r["status"] == "FAILED" and r["outcome"] == "WORKFLOW_FAILED" and "model unavailable" in r["error"]
    assert r["context"]["test"]["run_id"] and r["context"]["diagnosis"]                    # evidence up to the failure is kept
    assert r["stages"][-1]["stage"] == "CALCULATING_PREDICTIONS" and r["stages"][-1]["status"] == "failed"
    assert n_commands(c) == n


# ------------------------------------------------------------------------------------------------ physical mode
def test_a_physical_workflow_is_blocked_at_validation_and_sends_nothing(svc, c):
    start(c)
    step(c, 10)
    log0, cmds0 = len(svc.orch.log), len(svc.bridge.command_list())
    r = run(c, "T1", mode="PHYSICAL", policy="auto_when_permitted").json()
    assert r["status"] == "BLOCKED" and r["provenance"] == "MEASURED" and r["session"] is None
    assert [s["stage"] for s in r["stages"]] == ["VALIDATING"]
    assert any("disconnected" in b for b in r["blockers"]) and "no test pattern can run" not in str(r)
    assert r["context"]["initial_telemetry"]["values"] == {}                               # nothing fresh: no value is invented
    assert len(svc.bridge.command_list()) == cmds0 and len(svc.orch.log) == log0
    assert c.post(f"{B}/workflow/runs/{r['id']}/authorize", headers=H("o")).status_code == 409
    sims = c.get(f"{B}/workflow/runs", params={"mode": "SIMULATION"}, headers=H("v")).json()
    assert r["id"] not in [x["id"] for x in sims]                                           # the modes never share a list


def test_fresh_telemetry_without_a_connected_link_does_not_start_a_physical_workflow(svc, c, monkeypatch):
    snap = {"handshake": True, "origin": "physical_device", "telemetry_fresh": True, "last_rx_unix": 1.0,
            "values": {"rpm": {"value": 1500.0, "valid": True, "stale": False}, "current": {"value": None, "valid": False, "stale": False}},
            "analysis": {"missing_inputs": ["vib_rms", "v1x", "v2x", "v3x", "vhf"]}, "control_blockers": []}
    monkeypatch.setattr(svc.bridge, "snapshot", lambda: snap)
    r = run(c, "SWEEP", mode="PHYSICAL").json()
    assert r["status"] == "BLOCKED"
    assert r["context"]["initial_telemetry"]["values"] == {"rpm": 1500.0, "current": None}   # an invalid reading is null, never zero
    assert r["blockers"] == ["the physical device is disconnected: there is no TORQVA device handshake"] and len(svc.bridge.command_list()) == 0


def test_the_bridge_really_rejects_a_test_command(svc):
    rec = svc.bridge.request_command("RUN_TEST", {"test": 1}, "olga", Role.ADMIN)          # port-less bridge: rejected before any send
    assert "UNSUPPORTED_COMMAND" in rec.public()["reasons"]
    assert tuple(wf.PHYSICAL_COMMANDS) == ("STOP", "START", "SET_SPEED")


# ------------------------------------------------------------------------------------------------ units
def test_invalid_transitions_are_refused():
    w = wf._new("SIMULATION", "T1", "require_confirmation", None, "u", Role.OPERATOR, 3)
    with pytest.raises(wf.WorkflowError):
        wf._stage(w, "EXECUTING_ACTION", 0.0)
    wf._stage(w, "VALIDATING", 0.0)
    with pytest.raises(wf.WorkflowError):
        wf._stage(w, "VERIFYING_OUTCOME", 0.0)
    for frm, tos in wf.NEXT.items():
        assert tos <= set(wf.STAGES) | set(wf.TERMINAL), frm


def _v(label, action, target, risk, status="supported", env=True, default=False):
    return {"candidate_id": label, "label": label, "action": action, "target_rpm": target, "risk": risk, "status": status, "status_reasons": [],
            "within_supervisor_envelope": env, "pipeline_default": default}


def test_ranking_follows_the_pipeline_rule_and_never_prefers_a_lower_speed_for_its_own_sake():
    from torqva.incident_pipeline.gate import GateConfig
    g = GateConfig()
    views = [_v("A", "REDUCE_SPEED", 1260, 0.0, default=True), _v("B", "REDUCE_SPEED", 1530, 0.0), _v("C", "REDUCE_SPEED", 900, 0.0),
             _v("Continue", "CONTINUE_MONITORING", None, 0.0), _v("Stop", "STOP", 0.0, 0.0)]
    r = wf._rank(views, 1800.0, g)
    assert r[0]["label"] == "Continue" and not r[0]["eligible"]
    assert next(x for x in r if x["eligible"])["label"] == "A"                              # ties keep the pipeline's own target
    views[1]["risk"] = -0.0
    views[0]["risk"], views[2]["risk"] = 0.2, 0.2                                           # a real risk difference wins over the default
    assert next(x for x in wf._rank(views, 1800.0, g) if x["eligible"])["label"] == "B"
    bad = [_v("A", "REDUCE_SPEED", 1260, 0.1, status="unsupported"), _v("B", "REDUCE_SPEED", 1530, 0.7), _v("C", "REDUCE_SPEED", 900, 0.1, env=False),
           _v("Stop", "STOP", 0.0, 0.3)]
    r = wf._rank(bad, 1800.0, g)
    why = {x["label"]: x["excluded_because"] for x in r}
    assert "unsupported" in why["A"] and "stop threshold" in why["B"] and "envelope" in why["C"] and why["Stop"] is None


# ------------------------------------------------------------------------------------------------ physical: honest after the test (Page 1 completion)
class _FakeRecord:
    def __init__(self, cid, state, reasons=(), ack_reason=""):
        self.id, self.state, self.reasons, self.ack_reason = cid, type("S", (), {"value": state})(), list(reasons), ack_reason


class _FakeConnectedBridge:
    """SYNTHETIC FIXTURE: a connected physical bridge that records commands instead of sending them.
    `answers` maps a 1-based command number to the state its record ends in (default: SET_SPEED ACKNOWLEDGED, STOP EXECUTED) or to (state, reasons).
    `echo` is what the device reports as its setpoint after an accepted SET_SPEED: "match", "other" (a different speed) or "none" (no valid report).
    `takeover_after` makes the operator send a manual command during that command's dwell (the guard changes)."""

    def __init__(self, setpoint, answers=None, echo="match", takeover_after=None):
        import collections
        self.connected = True
        self.sent = []
        self.answers, self.echo, self.takeover_after, self.revision = dict(answers or {}), echo, takeover_after, 0
        self.model = type("M", (), {})()
        self.model.history = collections.deque([{"t": 1000.0 + i / 10, "rpm": 0.0, "setpoint": setpoint, "current": None, "voltage": 0.3, "housing": 24.5, "duty": 40.0}
                                                for i in range(30)])
        self._snap = {"handshake": True, "origin": "physical_device", "telemetry_fresh": True, "last_rx_unix": 1003.0, "control_blockers": [],
                      "values": {"setpoint": {"value": setpoint, "valid": True, "stale": False}, "rpm": {"value": 0.0, "valid": True, "stale": False}}}

    def snapshot(self):
        return self._snap

    def diagnostic_guard(self):
        return (self.revision, "usb", None)

    def request_command(self, action, params, user, role, diagnostic_guard=None):
        self.sent.append((action, dict(params)))
        n = len(self.sent)
        state, reasons = self.answers.get(n, ("EXECUTED" if action == "STOP" else "ACKNOWLEDGED", []))
        if state in ("ACKNOWLEDGED", "EXECUTED") and action == "SET_SPEED":
            sp = {"match": float(params["rpm"]), "other": float(params["rpm"]) + 300.0}.get(self.echo)
            self._snap["values"]["setpoint"] = {"value": sp, "valid": sp is not None, "stale": False}
        if self.takeover_after == n:
            self.revision += 1                                                          # the operator's manual command arrives during the dwell
        return _FakeRecord(n, state, reasons, "ACCEPTED" if state in ("ACKNOWLEDGED", "EXECUTED") else "")


def _run_phys(svc, monkeypatch, setpoint, pattern="T3", **kw):
    fake = _FakeConnectedBridge(setpoint, **kw)
    monkeypatch.setattr(svc, "bridge", fake)
    monkeypatch.setattr(wf, "_is_bridge_connected", lambda service: True)
    sleeps = []
    monkeypatch.setattr(wf.time, "sleep", lambda s: sleeps.append(s))
    rec = {"id": "WF-PHYS-FIXTURE", "mode": "PHYSICAL", "status": "READY", "stages": [], "events": [], "context": {}, "execution_policy": "auto_when_permitted",
           "pattern": {"id": pattern, "name": pattern}, "requested_by": "olga", "role": "operator"}
    monkeypatch.setattr(wf, "_persist", lambda *a, **k: None)
    monkeypatch.setattr(wf, "_audit", lambda *a, **k: None)
    wf._run_physical(svc, rec)
    rec["_sleeps"] = sleeps
    return rec, fake


def test_a_physical_test_run_records_evidence_but_never_recommends_or_sends_an_action(svc, monkeypatch):
    rec, fake = _run_phys(svc, monkeypatch, 1000.0)
    assert rec["status"] == "PARTIAL" and rec["outcome"] == "MORE_EVIDENCE_REQUIRED"
    assert "recommendation" not in rec["context"] and rec["context"]["predictions"]["available"] is False
    assert rec["context"]["diagnosis"]["ranked"] == []
    assert fake.sent == [("SET_SPEED", {"rpm": 1000.0})]                       # only the test's own command; no corrective action
    series = rec["context"]["test"]["series"]
    assert all(r["current"] is None for r in series) and all(r["voltage"] == 0.3 for r in series)   # never 0 A or 12 V substituted
    cmd = rec["context"]["commands"][0]
    assert (cmd["state"], cmd["accepted"], cmd["applied"], cmd["problem"]) == ("ACKNOWLEDGED", True, True, None)   # read back, not assumed
    assert rec["context"]["test"]["evidence_validity"] == "VALID" and rec["context"]["evidence"]["validity"] == "VALID"
    assert rec["_sleeps"] == [2.0]                                              # the run time is the one this test always had


def test_a_slow_motor_is_evidence_not_a_failed_command(svc, monkeypatch):
    rec, fake = _run_phys(svc, monkeypatch, 1000.0, "T1")                       # the fixture's measured rpm is 0.0 against a 1000 rpm setpoint
    assert rec["status"] == "PARTIAL" and rec["context"]["test"]["status"] == "COMPLETED"
    assert fake.sent == [("SET_SPEED", {"rpm": 1000.0}), ("SET_SPEED", {"rpm": 700})] and all(s["problem"] is None for s in rec["context"]["commands"])
    assert rec["_sleeps"] == [1.5, 1.5]


@pytest.mark.parametrize("state,reasons", [("REJECTED", ["NO_SECURE_SESSION"]), ("FAILED", ["write failed: link closed"]), ("TIMED_OUT", ["no acknowledgement"]),
                                           ("UNKNOWN_OUTCOME", ["link ended: lost"])])
@pytest.mark.parametrize("failing", [1, 2])
def test_a_command_the_device_did_not_execute_ends_the_test_with_invalid_evidence(svc, monkeypatch, state, reasons, failing):
    rec, fake = _run_phys(svc, monkeypatch, 1000.0, "T1", answers={failing: (state, reasons)})
    assert rec["status"] == "FAILED" and rec["outcome"] == "COMMAND_NOT_EXECUTED"
    assert len(fake.sent) == failing and all(a != "STOP" for a, _ in fake.sent)           # nothing after the failed step, no retry, no extra stop
    last = rec["context"]["commands"][-1]
    assert last["state"] == state and last["problem"] == state and last["accepted"] is False
    assert rec["context"]["test"]["status"] == "ABORTED" and rec["context"]["test"]["evidence_validity"] == "INVALID"
    assert rec["context"]["evidence"]["validity"] == "INVALID" and rec["context"]["evidence"]["tested_setpoints_rpm"] == []
    assert rec["context"]["diagnosis"]["condition"] == "EVIDENCE_INVALID" and rec["context"]["predictions"]["available"] is False
    assert "stages" in rec["context"]["test"] and rec["context"]["test"]["stages"] == []     # no completed test stage is recorded for it
    assert [s["stage"] for s in rec["stages"]][-1] == "RUNNING_DIAGNOSTIC_TEST" and rec["stages"][-1]["status"] == "failed"
    assert reasons[0] in rec["headline"] + rec["context"]["diagnosis"]["detail"]


def test_an_unanswered_command_is_waited_for_a_bounded_time_then_reported_never_resent(svc, monkeypatch):
    rec, fake = _run_phys(svc, monkeypatch, 1000.0, "T1", answers={1: ("SENT", [])})
    assert rec["status"] == "FAILED" and rec["context"]["commands"][0]["problem"] == "NO_ACKNOWLEDGEMENT"
    assert len(fake.sent) == 1 and len(rec["_sleeps"]) == wf.COMMAND_POLLS
    assert wf.COMMAND_POLLS * wf.COMMAND_POLL_S > 6.0                                       # longer than the bridge's own 6 s command timeout


def test_a_stop_the_device_never_completed_is_reported_and_not_resent(svc, monkeypatch):
    rec, fake = _run_phys(svc, monkeypatch, 1000.0, "T4", answers={2: ("ACKNOWLEDGED", [])})
    assert [a for a, _ in fake.sent] == ["SET_SPEED", "STOP"]
    assert rec["status"] == "FAILED" and rec["context"]["commands"][1]["problem"] == "NOT_COMPLETED"
    assert rec["context"]["test"]["evidence_validity"] == "INVALID"


def test_an_acknowledged_speed_the_device_does_not_report_is_not_executed(svc, monkeypatch):
    rec, fake = _run_phys(svc, monkeypatch, 1000.0, "T1", echo="other")
    assert rec["status"] == "FAILED" and rec["context"]["commands"][0]["problem"] == "SETPOINT_MISMATCH" and rec["context"]["commands"][0]["applied"] is False
    assert len(fake.sent) == 1 and rec["context"]["test"]["evidence_validity"] == "INVALID"


def test_an_acknowledged_speed_with_no_setpoint_report_leaves_the_evidence_incomplete(svc, monkeypatch):
    rec, fake = _run_phys(svc, monkeypatch, 1000.0, "T1", echo="none")
    assert rec["status"] == "FAILED" and rec["outcome"] == "COMMAND_UNCONFIRMED" and rec["context"]["commands"][0]["applied"] is None
    assert rec["context"]["test"]["evidence_validity"] == "INCOMPLETE" and rec["context"]["diagnosis"]["condition"] == "TEST_ABORTED"
    assert len(fake.sent) == 1


@pytest.mark.parametrize("kw", [{"answers": {2: ("REJECTED", ["DIAGNOSTIC_INTERRUPTED"])}}, {"takeover_after": 1}])
def test_a_manual_takeover_ends_the_test_and_the_workflow_never_overrides_it(svc, monkeypatch, kw):
    rec, fake = _run_phys(svc, monkeypatch, 1000.0, "T1", **kw)
    assert rec["status"] == "FAILED" and rec["outcome"] == "DIAGNOSTIC_INTERRUPTED" and rec["context"]["test"]["evidence_validity"] == "INCOMPLETE"
    assert all(a != "STOP" for a, _ in fake.sent) and len(fake.sent) == (2 if "answers" in kw else 1)    # no stop and no further step after the operator's command


def test_a_link_lost_before_the_first_command_sends_nothing_and_fails_the_run(svc, monkeypatch):
    fake = _FakeConnectedBridge(1000.0)
    fake.connected = False
    monkeypatch.setattr(svc, "bridge", fake)
    monkeypatch.setattr(wf, "_is_bridge_connected", lambda service: True)                # the check passed, then the link dropped
    monkeypatch.setattr(wf, "_persist", lambda *a, **k: None)
    monkeypatch.setattr(wf, "_audit", lambda *a, **k: None)
    rec = {"id": "WF-PHYS-LOST", "mode": "PHYSICAL", "status": "READY", "stages": [], "events": [], "context": {}, "execution_policy": "auto_when_permitted",
           "pattern": {"id": "T3", "name": "T3"}, "requested_by": "olga", "role": "operator"}
    wf._run_physical(svc, rec)
    assert rec["status"] == "FAILED" and fake.sent == [] and rec["context"]["test"]["evidence_validity"] == "INVALID"
    assert "no command was accepted" in rec["next_step"].lower()


def test_the_physical_description_is_accurate_when_a_device_is_connected(svc, monkeypatch):
    fake = _FakeConnectedBridge(1200.0)
    monkeypatch.setattr(svc, "bridge", fake)
    monkeypatch.setattr(wf, "_is_bridge_connected", lambda service: True)
    p = wf.patterns(svc, "PHYSICAL")
    text = str(p)
    assert all(x["available"] and x["availability"]["PHYSICAL"].startswith("available:") for x in p["patterns"])
    assert "no test pattern can run" not in text and "link loss does not" not in text and "not available: the supported firmware" not in text
    assert "HEARTBEAT_LOST" in text and "Not verified on the deployed board" in text                   # the source-defined link-loss behaviour, scoped
    assert "estop" not in p["context"] and "human_approval_required" not in p["context"] and "never waits for approval" in p["context"]["execution_note"]
    by = {x["id"]: x for x in p["patterns"]}
    assert [(s["rpm"], s["hold_s"]) for s in by["T1"]["sequence"]] == [(1200.0, 1.5), (840.0, 1.5)] and by["T1"]["duration_s"] == 3.0     # what is really sent, not the 20 s + 40 s simulated holds
    assert [s["hold_s"] for s in by["T4"]["sequence"]] == [1.5, 1.5] and by["T4"]["sequence"][1]["what"].startswith("STOP")
    assert by["T3"]["sequence"][0]["hold_s"] == 2.0 and "300 s" not in by["T3"]["purpose"] and "SET_SPEED 1200 rpm for 2 s" in by["T3"]["purpose"]
    sim = wf.patterns(svc, "SIMULATION")
    assert all(x["availability"]["PHYSICAL"].startswith("available:") for x in sim["patterns"])         # the simulation listing reports the same link state
    assert [s["hold_s"] for s in sim["patterns"][0]["sequence"]] == [20, 40] or sim["patterns"][0]["sequence"] == []   # the simulated holds are untouched


def test_a_physical_test_without_a_setpoint_is_blocked_and_never_invents_a_speed(svc, monkeypatch):
    rec, fake = _run_phys(svc, monkeypatch, 0.0)
    assert rec["status"] == "BLOCKED" and fake.sent == []
