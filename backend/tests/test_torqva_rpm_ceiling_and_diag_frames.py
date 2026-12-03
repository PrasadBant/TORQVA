"""The speed ceiling can never exceed the verified operating range (3000 RPM), a stale stored limit is clamped on load, and the controller/Hall diagnostic frames parse."""
import json

import pytest

from torqva.control.commands import validate_motion_parameters
from torqva.device.wire_protocol import FrameError, parse_frame
from torqva.safety.device_config import OperatingConfigManager, validate_operating_limits
from torqva.safety.operating_policy import NOMINAL_RPM_MAX, PhysicalControlPolicy


def test_the_default_policy_refuses_a_speed_above_the_operating_range():
    p = PhysicalControlPolicy()
    assert p.max_rpm == NOMINAL_RPM_MAX == 3000.0
    assert validate_motion_parameters("SET_SPEED", {"rpm": 3000}, p) is None
    for rpm in (3001, 6000, 10000, 20000):
        assert validate_motion_parameters("SET_SPEED", {"rpm": rpm}, p) is not None
    # even a policy that leaves the limit unset falls back to the operating range, not 35000
    assert validate_motion_parameters("SET_SPEED", {"rpm": 6000}, PhysicalControlPolicy(max_rpm=None)) is not None


def test_a_stored_limit_above_the_operating_range_is_clamped_on_load(tmp_path):
    f = tmp_path / "device_config.json"
    f.write_text(json.dumps({"enabled": True, "limits": {"max_current_a": 3.2, "max_duty_pct": 100.0, "max_rpm": 20000.0, "max_temp_c": 60.0,
                                                          "max_voltage_v": 25.5, "min_voltage_v": 1.0, "version": 7}}), encoding="utf-8")
    m = OperatingConfigManager(path=str(f), auto_init=False)
    assert m.load_error is None and m.enabled
    assert m.limits["max_rpm"] == 3000.0 and m.clamped_on_load


def test_a_new_limit_above_the_operating_range_is_refused():
    base = {"max_current_a": 3.2, "max_duty_pct": 100.0, "max_rpm": 3000.0, "max_temp_c": 60.0, "max_voltage_v": 25.5, "min_voltage_v": 1.0, "version": 8}
    assert validate_operating_limits(dict(base))["max_rpm"] == 3000.0
    with pytest.raises(ValueError):
        validate_operating_limits({**base, "max_rpm": 30000.0})


CTL = ('{"t":"ctl","seq":12,"ts":34567,"p":[20000,17400,22060],"acc":1234,"rej":5,"rc":2,"ag":14,"rr":3450,"rw":3040,"rf":3300,"ff":34.1,"kp":-1.35,"ki":4.80,'
       '"rq":38.1,"ap":38.0,"vc":1.01,"fl":132,"ps":900,"pf":901,"lx":210,"lp":10050,"mn":2700,"mx":3500}')
CFGX = ('{"t":"cfgx","seq":13,"ts":34600,"elf":"f0b6417983370e38","build":"Dec  2 2026 00:11:00","src":"4a0896e26258","kp":0.00450,"ki":0.01800,"max_rpm":3000,'
        '"max_duty":100.0,"vmin":1.00,"vmax":25.50,"ru":300.0,"rd":300.0,"db":25.0,"dbh":15.0,"vnom":12.0,"trim":25.0,"ff":1,"pg":1,"ffn":6,"nvs":1,"nl":1}')


def test_ctl_and_cfgx_frames_parse_and_bad_fields_are_rejected():
    c = parse_frame(CTL)
    assert c["t"] == "ctl" and c["p"] == [20000, 17400, 22060] and c["rw"] == 3040.0 and c["fl"] == 132
    x = parse_frame(CFGX)
    assert x["elf"] == "f0b6417983370e38" and x["max_rpm"] == 3000.0 and x["ff"] == 1
    bad = json.loads(CTL); bad["p"] = [1, 2]
    with pytest.raises(FrameError):
        parse_frame(json.dumps(bad))
    bad = json.loads(CTL); bad["rf"] = -5
    with pytest.raises(FrameError):
        parse_frame(json.dumps(bad))
