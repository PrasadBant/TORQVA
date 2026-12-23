"""What leaves the backend as a file or a log: no cell a spreadsheet runs, no key or message authentication code in a line a viewer can read."""
import csv
import io

import pytest

from torqva.access.hardening import spreadsheet_safe
from torqva.device import hardware_diag


@pytest.mark.parametrize("cell,out", [("=cmd|' /C calc'!A0", "'=cmd|' /C calc'!A0"), ("+x", "'+x"), ("-x", "'-x"), ("@SUM(A1)", "'@SUM(A1)"), ("\t=1", "'\t=1"),
                                      ("-5.25", "-5.25"), ("+3", "+3"), (-5.25, -5.25), (None, None), ("", ""), ("plain", "plain"), ("a=b", "a=b")])
def test_only_text_that_starts_like_a_formula_changes(cell, out):
    assert spreadsheet_safe(cell) == out


def test_the_hardware_log_export_cannot_carry_a_formula():
    row = {"at": 0, "type": "event", "source": "device", "device_id": "=1+1", "transport": None, "component": "@x", "text": "=HYPERLINK(1)", "error": None, "recovery": "-go"}
    body, media, _ = hardware_diag.export_logs([row], "csv")
    cells = list(csv.reader(io.StringIO(body)))[1]
    assert media == "text/csv" and not [c for c in cells if c.startswith(("=", "+", "-", "@"))]
    assert "=HYPERLINK(1)" in cells[6]                       # still readable


def test_the_recovery_export_uses_the_same_rule():
    from torqva.intelligence.recovery import _SafeWriter
    buf = io.StringIO()
    _SafeWriter(csv.writer(buf)).writerow(["=1+1", -2.5, None])
    assert buf.getvalue().strip() == "'=1+1,-2.5,"


def test_raw_device_lines_reach_a_viewer_without_codes_or_passphrases():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import hashlib
    from torqva.access.auth import TokenAuth
    from torqva.api.routes import create_router
    from torqva.service import SimulationService
    service, token, mac = SimulationService(), "viewer-token-for-this-test", "ab12" * 16
    service.bridge.serial_logs.append({"ts_unix": 1.0, "level": "RX", "transport": "usb", "msg": '{"t":"ack","id":7,"m":"' + mac + '"} psk=hunter2hunter2'})
    app = FastAPI()
    app.include_router(create_router(service, TokenAuth([{"sha256": hashlib.sha256(token.encode()).hexdigest(), "user": "v", "role": "viewer"}])))
    c = TestClient(app, headers={"Authorization": f"Bearer {token}"})
    for path in ("/device/logs", "/device/logs/download", "/device/logs/download?format=jsonl"):
        r = c.get("/api/torqva" + path)
        assert r.status_code == 200 and "ack" in r.text
        assert mac not in r.text and "hunter2" not in r.text
