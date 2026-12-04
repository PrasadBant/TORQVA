"""Shared, expensive-to-build simulation stack (baseline detector, thermal model, hypotheses, C4 models)."""
import os
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

# Hardware isolation for the WHOLE session, set at import time. The autouse fixture below repeats it per test, but module- and session-scoped
# fixtures (for example a module-wide SimulationService) are created before any function-scoped fixture runs, so without this they would start
# the USB auto-connector (scan=True), inherit a device port or the unlock flag from the shell, and read the operator's real commissioning record.
_ISOLATED = tempfile.mkdtemp(prefix="torqva-tests-")
for _k in ("TORQVA_DEVICE_PORT", "TORQVA_FORCE_UNLOCK"):
    os.environ.pop(_k, None)
os.environ["TORQVA_AUTOCONNECT"] = "0"
os.environ["TORQVA_DEVICE_CONFIG_FILE"] = os.path.join(_ISOLATED, "device_config.json")
os.environ["TORQVA_DEVICE_KEYS_FILE"] = os.path.join(_ISOLATED, "device_keys.json")
os.environ["TORQVA_PROVISIONING_HISTORY"] = os.path.join(_ISOLATED, "wifi_provisioning_history.json")      # tests never touch the operator's real job history
os.environ["TORQVA_LINK_LOG"] = os.path.join(_ISOLATED, "link_log")      # and never write their simulated device links into the bench link log (.tmp/link_log)
os.environ["TORQVA_INCIDENTS_FILE"] = os.path.join(_ISOLATED, "diagnostic_incidents.json")    # never the operator's real incident registry
os.environ["TORQVA_SESSIONS_DIR"] = os.path.join(_ISOLATED, "sessions")        # recordings made by tests never reach the real sessions folders
os.environ["TORQVA_REFERENCES_FILE"] = os.path.join(_ISOLATED, "physical_references.json")    # never the operator's real reference registry
os.environ["TORQVA_COPILOT"] = "0"          # the suite never calls a local language model (tests that need one inject a fake client)

# The session recorder is a module-level singleton writing to ./sessions (backend/sessions when run from backend/). Tests must never add
# recordings there: they were appearing as "physical" sessions in historical diagnosis with fixture data and relative timestamps.
from torqva.telemetry.recording import recorder as _recorder
_recorder.base_dir = Path(_ISOLATED) / "sessions"

from torqva.analysis.detection import BaselineDetector, ThermalTracker
from torqva.analysis.diagnostics import DiagnosticsModel
from torqva.analysis.hypotheses import HYPS, HypothesisModel
from torqva.models.schemas import Hypothesis
from torqva.simulation.sim import MotorSim

SPEEDS = [900, 1200, 1500, 1800, 2100]


@pytest.fixture(scope="session")
def stack():
    det, tt = BaselineDetector(), ThermalTracker()
    sim = MotorSim(0)
    data = []
    for sp in SPEEDS:
        sim.set_setpoint(sp); data += sim.run(90)
    assert tt.fit(data)
    tt.reset(data[0].housing)
    for w in data:
        tt.update(w)
    det.fit(data)

    def zs_for(h, sev, seed, sp=1500, n=30, pre=60):
        s = MotorSim(seed); s.set_setpoint(sp)
        s.run(pre if h != Hypothesis.COOLING_FAILURE else 400)
        s.inject(h, sev)
        ws = s.run(n if h != Hypothesis.COOLING_FAILURE else 600)
        tt.reset(ws[0].housing)
        out = []
        for w in ws:
            tt.update(w)
            sc = det.score(w)
            if sc.z is not None:
                out.append(sc.z)
        return out

    hm = HypothesisModel()
    samples = {h: [] for h in HYPS}
    for h in HYPS:
        for sev in (0.3, 0.5, 0.8):
            for seed in (101, 102):
                for sp in (1200, 1800):
                    samples[h] += zs_for(h, sev, seed, sp)[-20:]
    hm.fit(samples)
    dm = DiagnosticsModel()
    dm.learn(tt, seeds=(1, 2))
    return det, tt, hm, dm, zs_for


@pytest.fixture(params=["asyncio"])
def anyio_backend(request):
    """The TCP server is written against asyncio (asyncio.get_running_loop / start_server / StreamWriter) and the project's dependencies do not include trio.
    `@pytest.mark.anyio` tests therefore run on the asyncio backend only: a trio run would exercise asyncio-specific code outside an asyncio loop, which tests nothing real."""
    return request.param


@pytest.fixture(autouse=True)
def _reset_device_operation_lock():
    """The device operation lock is process-wide. A test that leaves a deployment or job unfinished must not block the next test."""
    from torqva.device.operation_lock import DEVICE_OPERATIONS
    DEVICE_OPERATIONS._active = None
    DEVICE_OPERATIONS._quarantine = None
    yield
    DEVICE_OPERATIONS._active = None
    DEVICE_OPERATIONS._quarantine = None


@pytest.fixture(autouse=True)
def _isolated_device_config_file(tmp_path, monkeypatch):
    """Tests never read or write the operator's real operating config record."""
    monkeypatch.setenv("TORQVA_AUTOCONNECT", "0")                     # tests never scan or open real ports
    monkeypatch.setenv("TORQVA_DEVICE_CONFIG_FILE", str(tmp_path / "device_config.json"))
    monkeypatch.setenv("TORQVA_DEVICE_KEYS_FILE", str(tmp_path / "device_keys.json"))
    monkeypatch.setenv("TORQVA_PROVISIONING_HISTORY", str(tmp_path / "wifi_provisioning_history.json"))
    monkeypatch.setenv("TORQVA_HARDWARE_FILE", str(tmp_path / "hardware_state.json"))
    monkeypatch.setenv("TORQVA_CALIBRATION_FILE", str(tmp_path / "hardware_calibration.json"))
    monkeypatch.setenv("TORQVA_NETWORKS_FILE", str(tmp_path / "saved_networks.json"))
    monkeypatch.setenv("TORQVA_FIRMWARE_DIR", str(tmp_path / "firmware"))                       # releases, jobs, the source workspace and build folders never land in backend/data
