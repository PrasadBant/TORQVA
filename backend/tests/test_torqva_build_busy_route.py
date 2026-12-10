"""A build never starts beside a deployment: the route refuses with BUSY while a flash, Build & Flash or restore job is active (the flash service refuses the reverse)."""
import pytest

from test_torqva_studio_integrity import api, H  # noqa: F401  (the app fixture over a temp firmware dir)


@pytest.mark.parametrize("kind", ["flash", "build_flash", "restore"])
def test_a_build_is_refused_while_a_deployment_job_is_active(api, kind):
    job = api.svc.firmware_jobs.create(kind, "adam", device_id="RIG-1")
    assert job["state"] not in ("DONE", "FAILED")
    r = api.post("/api/torqva/firmware/builds", json={"project": "torqva", "env": "esp32s3_uart_wireless"}, headers=H("a"))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "BUSY" and kind in r.json()["detail"]["message"]
