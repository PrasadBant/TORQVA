"""Phase 3 reliability: a live detector that raises stops simulated time with the reason; no verdict, incident or corrective action comes out of the failure,
and the run continues once the detector works again. (Missing measurements: test_torqva_p2c_domain.py; a failing clock step: test_torqva_sim_clock.py.)"""
from __future__ import annotations

import copy
import time

from torqva.service import SimulationService
from test_torqva_p2c_domain import _scenario, _speed_actions


def test_a_detector_that_raises_pauses_the_clock_and_takes_no_action(tmp_path):
    svc = SimulationService(store=str(tmp_path / "s.db"))
    svc.load_scenario(copy.deepcopy(_scenario(91030, 200)))
    svc.step(20)
    good = svc.orch.det.score

    def broken(*a, **k):
        raise FloatingPointError("singular matrix")
    svc.orch.det.score = broken
    setpoint = svc.orch.dev.sim.setpoint
    svc.clock_command("run")
    deadline = time.time() + 15
    while svc.clock.status()["state"] != "PAUSED" and time.time() < deadline:
        time.sleep(0.05)
    st = svc.clock.status()
    assert st["state"] == "PAUSED" and "singular matrix" in st["error"], st
    assert svc.orch.inc is None and not _speed_actions(svc.orch) and svc.orch.dev.sim.setpoint == setpoint
    svc.orch.det.score = good
    now = svc.orch.now
    svc.step(5)
    assert svc.orch.now > now and svc.orch.inc is None
