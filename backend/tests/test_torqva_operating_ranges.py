"""Verification tests for TORQVA two-tier RPM operating range (0-2400 regular, 2400-3000 extended) and PWM policy."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "backend" / "tests"))

from torqva.device.serial_bridge import DeviceBridge  # noqa: E402
from torqva.device.transport import MemoryTransport  # noqa: E402
from torqva.safety.device_config import OperatingConfigManager  # noqa: E402
from torqva.safety.limits_manager import LimitsManager  # noqa: E402
from torqva.safety.operating_policy import (  # noqa: E402
    EFFECTIVE_PWM_LIMIT_PCT,
    EXTENDED_PWM_CANDIDATE_MAX_PCT,
    EXTENDED_PWM_CANDIDATE_MIN_PCT,
    EXTENDED_RPM_MAX,
    EXTENDED_RPM_MIN,
    HARDWARE_INVENTORY_V12,
    NOMINAL_RPM_MAX,
    PHYSICAL_RELATIONSHIP_FINDINGS,
    REGULAR_RPM_MAX,
    REGULAR_RPM_MIN,
    classify_rpm_zone,
)


def test_operating_policy_defines_two_tier_rpm_and_pwm_metadata():
    assert REGULAR_RPM_MIN == 0.0
    assert REGULAR_RPM_MAX == 2400.0
    assert EXTENDED_RPM_MIN == 2400.0
    assert EXTENDED_RPM_MAX == 3000.0
    assert NOMINAL_RPM_MAX == 3000.0
    assert EFFECTIVE_PWM_LIMIT_PCT == 70.0
    assert (EXTENDED_PWM_CANDIDATE_MIN_PCT, EXTENDED_PWM_CANDIDATE_MAX_PCT) == (80.0, 100.0)

    op = HARDWARE_INVENTORY_V12["operating_range"]
    assert op["regular_min_rpm"] == 0.0 and op["regular_max_rpm"] == 2400.0
    assert op["extended_min_rpm"] == 2400.0 and op["extended_max_rpm"] == 3000.0
    assert op["effective_pwm_limit_pct"] == 70.0
    assert op["extended_pwm_qualified"] is False
    assert op["pwm_policy"]["extended_candidate_min_pct"] == 80.0
    assert op["pwm_policy"]["extended_candidate_max_pct"] == 100.0
    assert "why_pwm_does_not_guarantee_rpm" in PHYSICAL_RELATIONSHIP_FINDINGS


def test_classify_rpm_zone_boundaries():
    assert classify_rpm_zone(None) == "UNKNOWN"
    assert classify_rpm_zone(float("nan")) == "UNKNOWN"
    assert classify_rpm_zone(0.0) == "REGULAR"
    assert classify_rpm_zone(2400.0) == "REGULAR"
    assert classify_rpm_zone(2401.0) == "EXTENDED"
    assert classify_rpm_zone(3000.0) == "EXTENDED"
    assert classify_rpm_zone(3150.0) == "OVERSPEED_WARN"
    assert classify_rpm_zone(3599.0) == "OVERSPEED_WARN"
    assert classify_rpm_zone(3600.0) == "CRITICAL_OVERSPEED"


def test_limits_manager_and_device_config_retain_70pct_pwm_and_3000rpm():
    mgr = LimitsManager()
    payload = mgr.get_limits()
    assert payload["limits"]["duty"]["value"] == 70.0
    assert payload["limits"]["duty"]["default"] == 70.0
    assert payload["limits"]["rpm"]["value"] == 3000.0
    assert payload["limits"]["rpm"]["regular_max_rpm"] == 2400.0
    assert payload["limits"]["rpm"]["extended_max_rpm"] == 3000.0
    assert payload["operating_range"]["effective_pwm_limit_pct"] == 70.0

    cfg_path = ROOT / "backend" / "data" / "device_config.json"
    mgr_cfg = OperatingConfigManager(str(cfg_path))
    assert mgr_cfg.limits is not None
    assert float(mgr_cfg.limits["max_duty_pct"]) == 70.0
    assert float(mgr_cfg.limits["max_rpm"]) == 3000.0
    summary = mgr_cfg.operating_range_summary()
    assert summary["active_max_duty_pct"] == 70.0
    assert summary["active_max_rpm"] == 3000.0
    assert summary["extended_pwm_qualified"] is False


def test_firmware_limits_header_declares_regular_and_extended_rpm_ceilings():
    text = (ROOT / "firmware" / "lib" / "torqva_core" / "safety" / "torqva_limits.h").read_text(encoding="utf-8")
    assert "float regular_max_rpm;" in text
    assert "float extended_max_rpm;" in text
    assert "l.regular_max_rpm = 2400.0f;" in text
    assert "l.extended_max_rpm = 3000.0f;" in text


def test_serial_bridge_snapshot_exposes_two_tier_control_limits():
    b = DeviceBridge()
    tr = MemoryTransport()
    b.connect(tr)
    snap = b.snapshot()
    cl = snap["control_limits"]
    assert cl["regular_max_rpm"] == 2400.0
    assert cl["extended_max_rpm"] == 3000.0
    assert cl["effective_pwm_limit_pct"] == 100.0
    assert cl["extended_pwm_candidate_pct"] == [80.0, 100.0]
    assert cl["extended_pwm_qualified"] is True
    b.disconnect()


def test_a_reset_to_defaults_records_the_limits_it_replaced():
    mgr = LimitsManager()
    mgr.update_limit("duty", value=55.0, user="tester")
    mgr.update_limit("rpm", enabled=False, user="tester")
    mgr.reset_defaults(user="tester")
    entry = mgr.get_limits()["change_log"][-1]
    assert entry["param"] == "ALL" and entry["user"] == "tester"
    assert entry["previous_limits"]["duty"] == {"value": 55.0, "enabled": True}
    assert entry["previous_limits"]["rpm"]["enabled"] is False
    assert mgr.get_limits()["limits"]["duty"]["value"] == 70.0            # the reset itself is unchanged: the defaults are back
