"""Page 2: the statistical baseline is conditioned on the commanded operating point.

Deliberate speed / PWM / Regular-Extended changes (including 2400-3000 rpm) must not create anomalies, while a real
load fault at a held setpoint still must.
"""
import pytest

from test_torqva_anomaly_detection import Clock, FakeService, DiagnosticsService, IncidentRegistry


def _run(seq, fault_after=None):
    clock = Clock()
    svc = FakeService(clock)
    diag = DiagnosticsService(svc, IncidentRegistry(None, wall=clock), wall=clock)
    out = []
    for rpm, n in seq:
        for i in range(n):
            clock.t += 1.0
            cur = 0.3 + rpm * 0.0008
            volt = 24.0 + ((i * 7) % 5) * 0.02 - rpm * 0.00005
            svc.bridge.push(rpm=rpm + (i % 3), duty=rpm / 30.0, volt=volt, cur=cur + (i % 2) * 0.01, housing=28.0, vib=0.05 + rpm * 1e-5)
            res = diag.anomaly.evaluate("PHYSICAL")
            out.append((rpm, i, [(a["signature"], a["severity"]) for a in res["anomalies"]]))
    return out


@pytest.mark.parametrize("seq", [
    [(1100, 40), (1900, 40), (1200, 40)],
    [(2100, 40), (2300, 40), (2500, 40), (2900, 40), (2100, 40)],
    [(500, 30), (900, 30), (1500, 30), (2300, 30), (2800, 30)],
])
def test_speed_and_mode_changes_raise_no_anomaly(seq):
    bad = [o for o in _run(seq) if o[2]]
    assert not bad, bad[:5]


def test_load_fault_at_held_setpoint_is_still_detected():
    clock = Clock()
    svc = FakeService(clock)
    diag = DiagnosticsService(svc, IncidentRegistry(None, wall=clock), wall=clock)
    for i in range(40):
        clock.t += 1.0
        svc.bridge.push(rpm=1500.0 + (i % 3), duty=50.0, volt=24.0 + (i % 5) * 0.02, cur=1.5 + (i % 2) * 0.01, housing=28.0, vib=0.05)
        diag.anomaly.evaluate("PHYSICAL")
    sigs = set()
    for i in range(12):
        clock.t += 1.0
        svc.bridge.push(rpm=1500.0 + (i % 3), duty=50.0, volt=24.0 + (i % 5) * 0.02, cur=2.6 + (i % 2) * 0.01, housing=28.0, vib=0.05)
        sigs |= {a["signature"] for a in diag.anomaly.evaluate("PHYSICAL")["anomalies"]}
    assert "ANOMALY_STAT_CURRENT" in sigs
