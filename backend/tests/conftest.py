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
# N workers each running numpy/torch with one thread per core oversubscribe the CPU several times over (measured: a 33 s fixture took 98 s). The matrices here are
# small, so a serial run gains nothing from more threads either.
for _t in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ.setdefault(_t, "1")

_ISOLATED = tempfile.mkdtemp(prefix="torqva-tests-")
from torqva import write_guard              # noqa: E402
# Every write below the real data folders is refused, in this process, in the xdist workers and in child processes that import torqva. The first process of the run names the
# log; the others inherit it. It is not lifted between two tests.
_GUARD_LOG = os.environ.get(write_guard.ENV_LOG) or os.path.join(_ISOLATED, "refused_writes.log")
write_guard.arm(_GUARD_LOG)
for _k in ("TORQVA_DEVICE_PORT", "TORQVA_FORCE_UNLOCK", "TORQVA_LAN_HOST", "TORQVA_LAN_ADAPTER", "TORQVA_OTA_PUBLIC_BASE_URL"):        # the address choices of the operator's shell never reach a test
    os.environ.pop(_k, None)
os.environ["TORQVA_LAN_ADAPTER_FILE"] = os.path.join(tempfile.mkdtemp(prefix="torqva-tests-lan-"), "lan_adapter.json")   # never the operator's saved adapter
os.environ["TORQVA_AUTOCONNECT"] = "0"
os.environ["TORQVA_ALLOWED_HOSTS"] = "testserver,t"      # the Host names of the in-process test clients; the backend answers only loopback names by default
os.environ["TORQVA_DEVICE_CONFIG_FILE"] = os.path.join(_ISOLATED, "device_config.json")
os.environ["TORQVA_DEVICE_KEYS_FILE"] = os.path.join(_ISOLATED, "device_keys.json")
os.environ["TORQVA_PROVISIONING_HISTORY"] = os.path.join(_ISOLATED, "wifi_provisioning_history.json")      # tests never touch the operator's real job history
os.environ["TORQVA_LINK_LOG"] = os.path.join(_ISOLATED, "link_log")      # and never write their simulated device links into the bench link log (.tmp/link_log)
os.environ["TORQVA_INCIDENTS_FILE"] = os.path.join(_ISOLATED, "diagnostic_incidents.json")    # never the operator's real incident registry
os.environ["TORQVA_SESSIONS_DIR"] = os.path.join(_ISOLATED, "sessions")        # recordings made by tests never reach the real sessions folders
os.environ["TORQVA_REFERENCES_FILE"] = os.path.join(_ISOLATED, "physical_references.json")    # never the operator's real reference registry
os.environ["TORQVA_COPILOT"] = "0"          # the suite never calls a local language model (tests that need one inject a fake client)

import app_build_cache                       # noqa: E402
import sim_model_fixtures                    # noqa: E402
app_build_cache.install()                                                      # several hundred tests build the whole API; see that file
os.environ["TORQVA_SIM_MODEL_CACHE"] = str(sim_model_fixtures.folder())      # fitted models are reused between tests, workers and runs; see that file
os.environ["TORQVA_SIM_FIT_PROCESSES"] = "0"                                  # a test that does fit a model does it in its own process, one worker per core


def pytest_sessionstart(session):
    """The controller of a parallel run fits the missing models once; without this every worker would fit the same ones at the same time."""
    if getattr(session.config.option, "numprocesses", None) and not hasattr(session.config, "workerinput") and not session.config.option.collectonly:
        sim_model_fixtures.warm()


def pytest_sessionfinish(session, exitstatus):
    """The engines catch a failed save, so a refused write would not fail the test that caused it. It fails the run."""
    if not hasattr(session.config, "workerinput") and write_guard.refusals(_GUARD_LOG):
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


def pytest_terminal_summary(terminalreporter):
    for line in write_guard.refusals(_GUARD_LOG)[:20]:
        terminalreporter.write_line(f"WRITE TO REAL DATA REFUSED: {line}", red=True)


# The session recorder is a module-level singleton writing to ./sessions (backend/sessions when run from backend/). Tests must never add
# recordings there: they were appearing as "physical" sessions in historical diagnosis with fixture data and relative timestamps.
from torqva.telemetry.recording import recorder as _recorder
_recorder.base_dir = Path(_ISOLATED) / "sessions"

from torqva.analysis.detection import BaselineDetector, ThermalTracker
from torqva.analysis.diagnostics import DiagnosticsModel
from torqva.analysis.hypotheses import HYPS, HypothesisModel
from torqva.models.schemas import Hypothesis
from torqva.safety.limits_manager import DEFAULT_LIMITS_CONFIG, limits_mgr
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


@pytest.fixture(autouse=True, scope="module")
def _no_shared_state_left_behind():
    """The recorder and the limits table are process-wide. A recording that a module left active, or a speed limit that it changed, appeared in the physical
    forecasts of whichever module ran next in the same process."""
    yield
    if _recorder.is_active():
        _recorder.stop_session()
    if limits_mgr._limits != DEFAULT_LIMITS_CONFIG:
        limits_mgr.reset_defaults("test isolation")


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


# ---- parallel scheduling (pytest-xdist, `--dist loadgroup`) -------------------------------------------------------------------------------
# Every module is one scheduling group: its module-scoped fixtures (trained models, simulation stacks, benchmark runs) are built once, on one worker,
# and its tests keep their file order, exactly as in a serial run. A handful of single tests cost far more than the whole rest of the suite split over
# the workers, so each of those is given a group of its own and runs beside the rest of its module instead of behind it. Nothing is skipped or
# deselected and no test is changed; only the worker a test runs on differs. The order below follows the measured time of each group (seven workers,
# 23 Dec 2026, docs/reports/performance-engineering-v1) and is a scheduling hint only: a wrong hint costs time, never a result.
_OWN_GROUP = {
    "test_torqva_p8_extended_suites.py::test_reference_ablation_arms_use_identical_scenarios": "ablation",
    "test_torqva_recovery_engine.py::test_independent_28_scenario_benchmark": "recovery28",
    "test_torqva_sim_experiments.py::test_every_template_runs_its_full_duration_without_a_protective_trip": "templates",
    "test_torqva_diagnostics.py::test_a_sustained_condition_does_not_flood_the_incident_history": "flood",
    "test_torqva_edge_ai.py::test_training_is_deterministic": "edgetrain",
}
_START_FIRST = ("test_torqva_firmware.py", "test_torqva_eval.py", "test_torqva_recovery_engine.py", "test_torqva_attestation.py", "test_torqva_p8_extended_suites.py",
                "test_torqva_performance_evaluation.py", "templates", "test_torqva_p13.py", "test_torqva_sim_reliability.py", "ablation", "test_torqva_edge_ai_workflow.py",
                "recovery28", "test_repo_integrity.py", "test_torqva_build_pipeline.py", "test_torqva_p2_datasets.py", "test_torqva_p11.py", "test_torqva_p2_harness.py",
                "test_torqva_deploy_audit.py", "uncached_live_fit", "flood", "test_torqva_diagnostics.py", "test_torqva_device_link.py", "test_torqva_p2c_isolation.py",
                "test_torqva_c2c4.py", "test_torqva_sim_evaluation.py", "uncached_research_fit", "test_torqva_p3_copilot.py", "edgetrain")


@pytest.hookimpl(tryfirst=True)          # before xdist's own hook reads the xdist_group markers
def pytest_collection_modifyitems(config, items):
    def group_of(item):
        mod = item.nodeid.split("::", 1)[0].replace("\\", "/").rsplit("/", 1)[-1]
        key = f"{mod}::{item.name}"
        return _OWN_GROUP.get(key, mod)
    for item in items:
        if item.get_closest_marker("xdist_group") is None:            # an explicit marker in a test file always wins
            item.add_marker(pytest.mark.xdist_group(name=group_of(item)))
    # Longest groups first, so the workers that finish early pick up the many small modules instead of idling behind a heavy one at the end.
    if not getattr(config.option, "numprocesses", None):            # a serial run keeps the plain collection order
        return
    rank = {g: i for i, g in enumerate(_START_FIRST)}
    items.sort(key=lambda it: rank.get((it.get_closest_marker("xdist_group").kwargs.get("name") if it.get_closest_marker("xdist_group") else ""), len(rank)))
