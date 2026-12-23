"""Feature audit (Oct 2026): the real API router, real SimulationService and real (port-less) device bridge, exercised over HTTP.

Covers what the older API tests did not: every route's authentication, the complete viewer/operator/admin matrix, device-command authorization,
the WebSocket handshake, commissioning validation through the API, simulation determinism and an honest non-recovery outcome.
No serial port is opened (conftest disables auto-connect for the whole session) and no command reaches any device.
"""
import hashlib
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

sys.path.insert(0, str(Path(__file__).parent.parent))

from torqva.api.recording_routes import create_recording_router
from torqva.api.warehouse_routes import create_warehouse_router
from torqva.api.routes import create_router, install_error_handlers
from torqva.access.auth import TokenAuth
from torqva.service import SimulationService
from torqva.telemetry.recording import recorder

P = "/api/torqva"
H = lambda t: {"Authorization": f"Bearer {t}"}
ENTRIES = [{"sha256": hashlib.sha256(t.encode()).hexdigest(), "user": u, "role": r} for t, u, r in
           (("v-tok", "vera", "viewer"), ("o-tok", "olga", "operator"), ("a-tok", "adam", "admin"))]

# The intended minimum role of every HTTP route (README / backend/README.md). A new route must be added here deliberately.
ROLE = {
    # Data platform (docs/architecture/DATA_PLATFORM.md)
    **{("GET", f"/warehouse/{x}"): "viewer" for x in ("overview", "sources", "sources/{sid}/quality", "sources/{sid}/lineage", "schemas", "tables", "runs", "runs/{run_id}", "jobs", "datasets",
                                                      "datasets/{name}/{version}/{part}")},
    ("POST", "/warehouse/query"): "viewer", ("POST", "/warehouse/jobs"): "operator", ("POST", "/warehouse/jobs/{jid}/cancel"): "operator", ("POST", "/warehouse/live"): "operator",
    ("POST", "/warehouse/datasets"): "operator", ("POST", "/warehouse/sources/{sid}/forget"): "admin",
    ("GET", "/health/software"): "viewer",
    ("GET", "/me"): "viewer", ("GET", "/evaluation/latest"): "viewer", ("GET", "/evaluation/c2c4"): "viewer",
    ("GET", "/status"): "viewer", ("GET", "/telemetry"): "viewer", ("GET", "/incidents"): "viewer", ("GET", "/decisions"): "viewer",
    ("GET", "/predictions"): "viewer", ("GET", "/commands"): "viewer", ("GET", "/prediction-checks"): "viewer", ("GET", "/outcomes"): "viewer",
    ("GET", "/cases"): "viewer", ("GET", "/log"): "viewer",
    ("GET", "/simulation/workbench/plan"): "viewer", ("GET", "/simulation/workbench/predict"): "viewer", ("POST", "/simulation/workbench/check"): "viewer",
    ("POST", "/simulation/workbench/sequence"): "operator", ("POST", "/simulation/workbench/request"): "operator",
    ("POST", "/simulation/workbench/adaptive"): "operator", ("POST", "/simulation/workbench/counterfactual"): "operator",
    ("GET", "/simulation/workbench/counterfactual/{rid}"): "viewer", ("POST", "/simulation/workbench/counterfactual/{rid}/rerun"): "operator",
    ("GET", "/workflow/patterns"): "viewer", ("POST", "/workflow/runs"): "operator", ("GET", "/workflow/runs"): "viewer",
    ("GET", "/workflow/runs/{wid}"): "viewer", ("POST", "/workflow/runs/{wid}/authorize"): "operator", ("POST", "/workflow/runs/{wid}/cancel"): "operator",
    ("GET", "/simulation/workbench/trace"): "viewer", ("GET", "/simulation/workbench/receipts"): "viewer", ("GET", "/simulation/workbench/receipts/{rid}"): "viewer",
    ("POST", "/simulation/start"): "operator", ("POST", "/simulation/step"): "operator", ("POST", "/approvals/approve"): "operator",
    ("POST", "/approvals/reject"): "operator", ("POST", "/commands/stop"): "viewer",
    ("GET", "/lab/regimes"): "viewer", ("GET", "/lab/checklist"): "viewer", ("GET", "/lab/sessions"): "viewer", ("GET", "/lab/sessions/{sid}"): "viewer",
    ("POST", "/lab/sessions"): "operator", ("POST", "/lab/sessions/{sid}/checklist"): "operator", ("POST", "/lab/sessions/{sid}/run"): "operator",
    ("POST", "/lab/sessions/{sid}/reveal"): "operator", ("POST", "/lab/sessions/{sid}/reproduce"): "operator", ("GET", "/lab/experiments"): "viewer",
    ("POST", "/lab/experiments"): "operator",
    ("GET", "/attestation/candidates"): "viewer", ("GET", "/attestation/candidates/{cid}"): "viewer", ("GET", "/attestation/references"): "viewer",
    ("GET", "/attestation/events"): "viewer", ("GET", "/attestation/warmup"): "viewer", ("POST", "/attestation/warmup/start"): "operator",
    ("POST", "/attestation/warmup/end"): "operator", ("POST", "/attestation/candidates"): "operator", ("POST", "/attestation/candidates/{cid}/refresh"): "operator",
    ("POST", "/attestation/candidates/{cid}/attest"): "operator", ("POST", "/attestation/candidates/{cid}/reject"): "operator",
    ("POST", "/attestation/candidates/{cid}/revoke"): "operator", ("POST", "/attestation/references/{version}/activate"): "operator",
    ("POST", "/attestation/references/rollback"): "operator",
    ("GET", "/audit"): "admin",
    ("GET", "/device/status"): "viewer", ("GET", "/device/history"): "viewer", ("GET", "/device/histories"): "viewer", ("GET", "/device/ports"): "admin", ("POST", "/device/connect"): "admin",
    ("POST", "/device/disconnect"): "admin", ("POST", "/device/commands"): "viewer", ("GET", "/device/commands"): "viewer",
    ("POST", "/device/rfid/enroll"): "operator", ("POST", "/device/rfid/cancel"): "operator", ("POST", "/device/rfid/remove"): "operator",
    ("GET", "/device/discover"): "viewer", ("POST", "/device/connect-ip"): "admin",
    ("GET", "/device/wifi"): "viewer", ("POST", "/device/wifi"): "admin", ("POST", "/device/restart"): "admin",
    ("GET", "/device/logs"): "viewer", ("GET", "/device/logs/download"): "viewer",
    ("GET", "/firmware/status"): "viewer", ("GET", "/firmware/releases"): "viewer", ("GET", "/firmware/releases/{rid}"): "viewer", ("POST", "/firmware/releases"): "admin",
    ("GET", "/firmware/deployments"): "viewer", ("GET", "/firmware/deployments/{dep_id}"): "viewer", ("GET", "/firmware/history"): "viewer",
    ("GET", "/firmware/studio/{project}/tree"): "viewer", ("GET", "/firmware/studio/{project}/file"): "viewer", ("PUT", "/firmware/studio/{project}/files"): "admin",
    ("POST", "/firmware/studio/{project}/reset"): "admin", ("PUT", "/firmware/studio/{project}/config"): "admin", ("GET", "/firmware/studio/{project}/revisions"): "viewer",
    ("GET", "/firmware/studio/{project}/revisions/{n}"): "viewer", ("GET", "/firmware/studio/{project}/revisions/{n}/file"): "viewer",
    ("GET", "/firmware/studio/{project}/revisions/{n}/diff"): "viewer", ("POST", "/firmware/studio/{project}/revisions/{n}/restore"): "admin",
    ("POST", "/firmware/builds"): "admin", ("POST", "/firmware/build-flash"): "admin", ("POST", "/firmware/flash"): "admin", ("POST", "/firmware/restore"): "admin",
    ("GET", "/firmware/jobs"): "viewer", ("GET", "/firmware/jobs/{job_id}"): "viewer", ("GET", "/firmware/jobs/{job_id}/log"): "viewer",
    ("POST", "/firmware/jobs/{job_id}/cancel"): "admin", ("GET", "/firmware/experiment/artifacts/{sha}"): "admin",
    ("GET", "/firmware/assistant/status"): "viewer", ("POST", "/firmware/assistant/analyze"): "admin",
    ("GET", "/provisioning/status"): "viewer", ("POST", "/provisioning/jobs"): "admin", ("GET", "/provisioning/jobs/{job_id}"): "viewer",
    ("GET", "/provisioning/history"): "viewer", ("POST", "/provisioning/scan"): "admin", ("POST", "/provisioning/network-switch"): "admin",
    ("POST", "/provisioning/recovery/clear"): "admin", ("POST", "/provisioning/gateway-cert"): "admin",
    ("GET", "/diagnostics/overview"): "viewer", ("GET", "/diagnostics/measurements"): "viewer", ("POST", "/diagnostics/analyze"): "viewer",
    ("GET", "/diagnostics/assessments"): "viewer", ("GET", "/diagnostics/incidents"): "viewer", ("GET", "/diagnostics/incidents/{iid}"): "viewer",
    ("POST", "/diagnostics/incidents/{iid}/notes"): "operator", ("POST", "/diagnostics/incidents/{iid}/reopen"): "operator",
    ("POST", "/diagnostics/incidents/{iid}/close"): "operator", ("GET", "/diagnostics/timeline"): "viewer",
    ("GET", "/diagnostics/recordings/audit"): "viewer", ("GET", "/diagnostics/sessions"): "viewer", ("POST", "/diagnostics/sessions/{sid}/analyze"): "viewer",
    ("GET", "/copilot/status"): "viewer", ("POST", "/copilot/chat"): "viewer", ("POST", "/copilot/feedback"): "viewer",
    ("GET", "/copilot/models"): "viewer", ("POST", "/copilot/report"): "viewer", ("POST", "/copilot/models/select"): "operator", ("POST", "/copilot/models/action"): "operator",
    ("GET", "/limits"): "viewer", ("PUT", "/limits"): "operator", ("POST", "/limits/reset"): "operator",
    ("POST", "/recording/start"): "operator", ("POST", "/recording/stop"): "operator", ("GET", "/recording/status"): "viewer",
    ("GET", "/recording/summary"): "viewer", ("GET", "/recording/sessions"): "viewer", ("GET", "/recording/sessions/{sid}"): "viewer",
    ("GET", "/recording/sessions/{sid}/summary"): "viewer", ("GET", "/recording/sessions/{sid}/export"): "viewer",
    ("GET", "/recording/sessions/{sid}/report"): "viewer", ("GET", "/recording/sessions/{sid}/rows"): "viewer",
    ("GET", "/recording/templates"): "viewer", ("GET", "/recording/workspace"): "viewer", ("GET", "/recording/sessions/{sid}/quality"): "viewer",
    ("POST", "/recording/sessions/{sid}/annotate"): "operator", ("POST", "/recording/sessions/{sid}/recover"): "operator",
    ("POST", "/recording/compare"): "viewer", ("POST", "/recording/import"): "operator",
    ("GET", "/device/diagnostics"): "viewer",
    ("GET", "/evaluation/physical"): "viewer", ("POST", "/history/reset"): "operator",
    ("GET", "/recovery/physical"): "viewer", ("POST", "/recovery/verify-physical"): "operator",
    ("GET", "/attestation/physical/candidates"): "viewer", ("GET", "/attestation/physical/candidates/{cid}"): "viewer",
    ("GET", "/attestation/physical/references"): "viewer", ("GET", "/attestation/physical/warmup"): "viewer",
    ("POST", "/attestation/physical/candidates/{cid}/attest"): "operator", ("POST", "/attestation/physical/candidates/{cid}/reject"): "operator",
    ("POST", "/attestation/physical/candidates/{cid}/revoke"): "operator", ("POST", "/attestation/physical/references/{version}/activate"): "operator",
    ("POST", "/attestation/physical/references/rollback"): "operator", ("POST", "/attestation/physical/warmup/start"): "operator",
    ("POST", "/attestation/physical/warmup/end"): "operator", ("POST", "/attestation/physical/capture"): "operator",
    ("GET", "/anomaly/state"): "viewer", ("POST", "/anomaly/analyze"): "viewer", ("GET", "/anomaly/correlation"): "viewer",
    ("POST", "/anomaly/acknowledge/{aid}"): "operator", ("POST", "/anomaly/sessions/{sid}/analyze"): "viewer",
    ("GET", "/prediction/state"): "viewer", ("POST", "/prediction/generate"): "viewer",
    ("POST", "/prediction/what-if"): "viewer", ("POST", "/prediction/sessions/{sid}/backtest"): "viewer",
    ("GET", "/recommendations/state"): "viewer", ("POST", "/recommendations/refresh"): "viewer",
    ("POST", "/recommendations/what-if"): "viewer", ("GET", "/recommendations/interventions/history"): "viewer",
    ("POST", "/recommendations/interventions"): "operator", ("POST", "/recommendations/interventions/apply-simulation"): "operator", ("GET", "/recommendations/handover/{int_id}"): "viewer",
    ("GET", "/recommendations/{rec_id}"): "viewer", ("POST", "/recommendations/{rec_id}/decide"): "operator",
    ("GET", "/investigation/state"): "viewer", ("POST", "/investigation/run"): "viewer",
    ("POST", "/investigation/hypotheses/{hid}/select"): "viewer", ("POST", "/investigation/hypotheses/{hid}/confirm"): "operator",
    ("GET", "/investigation/similar"): "viewer", ("POST", "/investigation/observations"): "operator",
    ("POST", "/investigation/experiments"): "operator", ("GET", "/investigation/history"): "viewer",
    ("GET", "/investigation/report"): "viewer", ("GET", "/investigation/handover"): "viewer",
    ("GET", "/recovery/state"): "viewer", ("POST", "/recovery/verify"): "operator",
    ("POST", "/recovery/records/{rid}/reevaluate"): "operator", ("GET", "/recovery/history"): "viewer",
    ("GET", "/recovery/records/{rid}"): "viewer", ("GET", "/recovery/report"): "viewer",
    ("GET", "/recovery/handover"): "viewer",
    # Page 7 Continuous Intelligence and Page 8 Performance Evaluation (never write to the device)
    ("GET", "/continuous/state"): "viewer", ("GET", "/continuous/report"): "viewer", ("POST", "/continuous/learn"): "operator", ("POST", "/continuous/datasets"): "operator", ("POST", "/continuous/training"): "operator",
    ("GET", "/continuous/jobs/{jid}"): "viewer", ("POST", "/continuous/jobs/{jid}/cancel"): "operator", ("GET", "/continuous/models/{mid}"): "viewer",
    ("POST", "/continuous/models/{mid}/compare"): "operator", ("POST", "/continuous/models/{mid}/shadow"): "operator",
    ("POST", "/continuous/models/{mid}/activate"): "operator", ("POST", "/continuous/models/{mid}/reject"): "operator",
    ("POST", "/continuous/rollback"): "operator", ("POST", "/continuous/knowledge"): "operator", ("POST", "/continuous/knowledge/{kid}/revoke"): "operator",
    ("GET", "/evaluation/state"): "viewer", ("GET", "/evaluation/applied"): "viewer", ("POST", "/evaluation/runs"): "operator", ("GET", "/evaluation/runs/{rid}"): "viewer",
    ("POST", "/evaluation/runs/{rid}/cancel"): "operator", ("GET", "/evaluation/runs/{rid}/report"): "viewer",
    # Hardware Manager (roles are what hardware_routes.py declares; docs/architecture/HARDWARE_MANAGER.md)
    ("GET", "/hardware/descriptor"): "viewer", ("GET", "/hardware/states"): "viewer", ("GET", "/hardware/pins"): "viewer", ("GET", "/hardware/pins/export"): "viewer", ("GET", "/hardware/events"): "viewer",
    ("POST", "/hardware/verification"): "admin", ("DELETE", "/hardware/verification/{component}"): "admin",
    ("GET", "/hardware/calibration"): "viewer", ("POST", "/hardware/calibration/{channel}/capture"): "operator", ("POST", "/hardware/calibration/{channel}/preview"): "operator",
    ("POST", "/hardware/calibration/{channel}/save"): "admin", ("POST", "/hardware/calibration/{channel}/restore"): "admin",
    ("GET", "/hardware/motor"): "viewer", ("GET", "/hardware/peripherals"): "viewer", ("GET", "/hardware/backup"): "admin", ("POST", "/hardware/restore"): "admin",
    ("GET", "/hardware/comms"): "viewer", ("POST", "/hardware/check"): "viewer", ("GET", "/hardware/logs"): "viewer", ("GET", "/hardware/logs/export"): "viewer",
    ("GET", "/hardware/recovery"): "viewer", ("POST", "/hardware/recovery"): "admin",
    ("GET", "/device/ports/identified"): "admin", ("POST", "/device/wifi-link/hold"): "admin", ("POST", "/device/wifi-link/release"): "admin",
    ("GET", "/device/networks"): "admin", ("GET", "/device/networks/laptop"): "admin", ("POST", "/device/networks"): "admin",
    ("DELETE", "/device/networks/{net_id}"): "admin", ("POST", "/device/networks/{net_id}/connect"): "admin",
}
# Device-facing OTA downloads: the ESP32 cannot hold a bearer token, so these take a single-use deployment token in the
# query string instead and refuse anything else with 403. They are listed here deliberately, never in ROLE.
DEVICE_TOKEN_ROUTES = {("GET", "/firmware/ota/{rid}/manifest"), ("GET", "/firmware/ota/{rid}/image")}
RANK = {"viewer": 0, "operator": 1, "admin": 2}
LIMITS = {"max_current_a": 2.5, "min_voltage_v": 18.0, "max_voltage_v": 24.0, "max_temp_c": 60.0, "max_rpm": 3000.0, "max_duty_pct": 30.0}


def make(service):
    app = FastAPI()
    auth = TokenAuth(ENTRIES)
    app.include_router(create_recording_router(service, recorder, auth))                        # the same routers, in the same order, as main.py mounts
    app.include_router(create_warehouse_router(service, auth))
    app.include_router(create_router(service, auth))
    install_error_handlers(app)                                                                 # as main.py does
    return app, TestClient(app)


@pytest.fixture(scope="module")
def ctx():
    service = SimulationService()
    app, c = make(service)
    yield service, app, c
    if service.bridge.autoconnect is not None:
        service.bridge.autoconnect.stop()


def http_routes(app):
    # OpenAPI exposes effective HTTP paths for both flattened and deferred FastAPI routers.
    return [
        (method.upper(), path[len(P):])
        for path, operations in app.openapi()["paths"].items()
        if path.startswith(P + "/")
        for method in operations
        if method in ("get", "post", "put", "patch", "delete")
    ]


def call(c, method, path, token=None):
    url = P + path.replace("{sid}", "L-0000").replace("{cid}", "C-0000").replace("{aid}", "A-0000").replace("{version}", "1").replace("{item_id}", "estop").replace("{rid}", "R-000000000000").replace("{dep_id}", "D-0000").replace("{job_id}", "J-0000").replace("{rec_id}", "REC-0000").replace("{int_id}", "INT-0000")
    return c.request(method, url, headers=H(token) if token else {}, json=None if method == "GET" else {})


# ------------------------------------------------------------------------------------------------ isolation of the test session itself
def test_the_test_session_never_scans_or_opens_a_serial_port(ctx):
    service, _, _ = ctx
    st = service.bridge.autoconnect.status()
    assert st["scan"] is False and st["port"] is None and st["attempts"] == 0
    assert service.bridge.snapshot()["connection"] == "DISCONNECTED"


# ------------------------------------------------------------------------------------------------ authentication of every route
def test_every_http_route_is_listed_with_an_intended_role(ctx):
    _, app, _ = ctx
    routes = set(http_routes(app))
    listed = set(ROLE) | DEVICE_TOKEN_ROUTES
    assert routes == listed, {"unlisted": sorted(routes - listed), "missing": sorted(listed - routes)}


def test_every_http_route_refuses_a_missing_or_wrong_token(ctx):
    _, app, c = ctx
    for method, path in http_routes(app):
        if (method, path) in DEVICE_TOKEN_ROUTES:
            continue
        assert call(c, method, path).status_code == 401, (method, path)
        assert call(c, method, path, "not-a-token").status_code == 401, (method, path)


def test_device_ota_downloads_refuse_a_missing_or_wrong_deployment_token_and_ignore_bearer_tokens(ctx):
    _, _, c = ctx
    for method, path in DEVICE_TOKEN_ROUTES:
        for token in (None, "not-a-token", "v-tok", "a-tok"):
            assert call(c, method, path, token).status_code == 403, (method, path, token)
        url = P + path.replace("{rid}", "R-000000000000") + "?t=" + "0" * 32
        assert c.request(method, url, headers=H("a-tok")).status_code == 403, (method, path)


def test_viewer_and_operator_are_refused_every_route_above_their_role_and_the_refusal_is_audited(ctx):
    _, app, c = ctx
    for (method, path), need in ROLE.items():
        for token, have in (("v-tok", "viewer"), ("o-tok", "operator")):
            if RANK[have] < RANK[need]:
                r = call(c, method, path, token)
                assert r.status_code == 403, (method, path, have, r.status_code)
    denied = c.get(P + "/audit", params={"kind": "denied"}, headers=H("a-tok")).json()
    assert any(d["actor"] == "olga" and d["detail"]["needed"] == "admin" for d in denied)


# ------------------------------------------------------------------------------------------------ physical commands (no device attached)
def test_operator_may_request_motion_and_every_role_may_request_stop(ctx):
    service, _, c = ctx
    for body in ({"action": "START", "duty_pct": 20}, {"action": "SET_SPEED", "rpm": 900},
                 {"action": "SET_PWM", "duty_pct": 20}, {"action": "SET_RAMP", "ramp_up": 10, "ramp_down": 5}):
        assert c.post(P + "/device/commands", json=body, headers=H("v-tok")).status_code == 403
        r = c.post(P + "/device/commands", json=body, headers=H("o-tok"))
        assert r.status_code == 200 and r.json()["state"] == "REJECTED"
        assert "DEVICE NOT CONNECTED" in r.json()["reasons"]
    for token in ("v-tok", "o-tok", "a-tok"):
        r = c.post(P + "/device/commands", json={"action": "STOP"}, headers=H(token))
        assert r.status_code == 200 and r.json()["state"] in ("REJECTED", "FAILED"), r.json()     # accepted as a request, refused: no device
    r = c.post(P + "/device/commands", json={"action": "START", "duty_pct": 20}, headers=H("a-tok")).json()
    assert r["state"] == "REJECTED" and r["reasons"], r                                           # authorised role, still refused: no device
    assert not any(x["state"] in ("EXECUTED", "ACKNOWLEDGED", "SENT") for x in service.bridge.command_list())


def test_the_retired_force_unlock_flag_relaxes_nothing(ctx, monkeypatch):
    """Blockers and interlocks are removed globally while unconnected command dispatch still rejects cleanly without hardware."""
    service, _, c = ctx
    monkeypatch.setenv("TORQVA_FORCE_UNLOCK", "1")
    b = service.bridge
    assert not hasattr(b, "control_blockers") and not b.session_active()
    snap = c.get(P + "/device/status", headers=H("a-tok")).json()
    assert "control_blockers" not in snap and "interlocks" not in snap and snap["session"]["active"] is False
    assert "estop_input" not in snap
    n = len(b.command_list())
    r = c.post(P + "/device/commands", json={"action": "START", "duty_pct": 20}, headers=H("a-tok")).json()
    assert r["state"] == "REJECTED" and r["reasons"] == ["DEVICE NOT CONNECTED"], r
    assert len(b.command_list()) == n + 1 and not any(x["state"] in ("EXECUTED", "ACKNOWLEDGED", "SENT") for x in b.command_list())
    src = Path(__file__).resolve().parents[1] / "torqva"
    assert not [f.name for f in src.rglob("*.py") if "FORCE_UNLOCK" in f.read_text(encoding="utf-8")]


def test_device_command_payloads_are_validated_and_bad_requests_are_recorded_as_rejected_never_sent(ctx):
    service, _, c = ctx
    post = lambda body: c.post(P + "/device/commands", json=body, headers=H("a-tok"))
    for body in ({}, {"action": "SET_SPEED", "rpm": "fast"}, {"action": "SET_SPEED", "rpm": -100}, {"action": "START", "duty_pct": 250}):
        assert post(body).status_code == 422, body                                                 # malformed or out of range: refused before the bridge
    nan = c.post(P + "/device/commands", content='{"action":"START","duty_pct":NaN}', headers={**H("a-tok"), "Content-Type": "application/json"})
    assert nan.status_code == 422
    unknown, no_rpm = post({"action": "SPIN"}).json(), post({"action": "SET_SPEED"}).json()        # well-formed but unusable: a recorded, rejected request
    assert unknown["state"] == "REJECTED" and unknown["reasons"] == ["UNSUPPORTED_COMMAND"]
    assert no_rpm["state"] == "REJECTED" and any("INVALID_PARAMETER" in r for r in no_rpm["reasons"])   # a missing value is never defaulted
    assert not any(x["state"] in ("EXECUTED", "ACKNOWLEDGED", "SENT") for x in service.bridge.command_list())


# ------------------------------------------------------------------------------------------------ WebSocket
def test_websocket_requires_a_valid_first_message_token_and_is_read_only(ctx):
    _, _, c = ctx
    with c.websocket_connect(P + "/ws") as ws:
        ws.send_json({"type": "auth", "token": "wrong"})
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_json()
        assert e.value.code == 4401
    with c.websocket_connect(P + "/ws") as ws:
        ws.send_json({"type": "auth", "token": "v-tok"})
        snap = ws.receive_json()
        assert snap["type"] == "snapshot" and snap["data"]["handshake"] is False and snap["data"]["origin"] == "none"
        ws.send_json({"type": "command", "action": "STOP"})                                          # commands are never accepted over the socket
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_json()
        assert e.value.code == 4400


# Removed commissioning routes must remain absent from the public API.
def test_commissioning_routes_are_absent(ctx):
    _, app, c = ctx
    assert not any("/device/commissioning" in path for _, path in http_routes(app))
    assert c.get(P + "/device/commissioning", headers=H("a-tok")).status_code == 404


# ------------------------------------------------------------------------------------------------ simulation: determinism and honest outcomes
def _run(seed, fault, clears_below_rpm, steps=6):
    service = SimulationService()
    _, c = make(service)
    c.post(P + "/simulation/start", json={"fault": fault, "severity": 0.6, "clears_below_rpm": clears_below_rpm, "seed": seed}, headers=H("o-tok"))
    for _ in range(steps):
        c.post(P + "/simulation/step", json={"seconds": 100}, headers=H("o-tok"))
    g = lambda path: c.get(P + path, headers=H("v-tok")).json()
    return g("/incidents"), g("/decisions"), g("/outcomes"), g("/commands"), g("/telemetry")


def test_the_same_scenario_and_seed_reproduce_the_same_incident_decisions_and_outcome():
    a, b = _run(11, "imbalance", 1500), _run(11, "imbalance", 1500)
    strip = lambda recs, keys: [{k: r.get(k) for k in keys} for r in recs]
    assert strip(a[0], ("state", "history")) == strip(b[0], ("state", "history"))
    assert strip(a[1], ("verdict", "reason")) == strip(b[1], ("verdict", "reason"))
    assert strip(a[2], ("outcome", "action", "command_executed")) == strip(b[2], ("outcome", "action", "command_executed"))
    assert [s["rpm"] for s in a[4]["samples"]] == [s["rpm"] for s in b[4]["samples"]]


def test_a_fault_that_does_not_clear_is_never_reported_as_recovered():
    incidents, decisions, outcomes, commands, _ = _run(12, "imbalance", None)              # clears_below_rpm=None: slowing down does not fix it
    assert incidents, "the injected fault was not detected"
    assert not any(o["outcome"] == "RECOVERED" for o in outcomes), outcomes
    for o in outcomes:                                                                          # any verdict names its evidence
        assert o["_provenance"] == "SIMULATED"
        if o.get("command_executed") is False:
            assert o["outcome"] != "RECOVERED"


# ------------------------------------------------------------------------------------------------ C1: missing data is never a healthy score
def test_c1_never_scores_an_invalid_or_non_finite_window_as_ok(stack):
    import dataclasses
    from torqva.simulation.sim import MotorSim
    det = stack[0]
    s = MotorSim(1); s.set_setpoint(1500); w = s.run(60)[-1]
    assert det.score(w).status == "OK" and det.score(w).value is not None                        # control: a healthy, valid window is scored
    for bad in (dataclasses.replace(w, valid=False), dataclasses.replace(w, vib_rms=float("nan")), dataclasses.replace(w, current=float("inf"))):
        sc = det.score(bad)
        assert sc.value is None and sc.status == "INVALID_INPUT" and not sc.anomalous, sc
