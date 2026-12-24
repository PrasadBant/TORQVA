"""Motor and peripheral configuration views, and configuration backup / restore.

The motor view keeps four kinds of value apart, because they are four different claims:

  rated        what the manufacturer says (not stored in this repository except where a document cites it; shown as a citation, never as a measured fact)
  firmware     what the firmware SOURCE sets (parsed from ``firmware/src/main.cpp`` and ``torqva_limits.h``: what the next build contains)
  effective    what the connected device reports it applies right now (the accepted ``cfg`` record, the mode, the live controller frames)
  validated    what was physically demonstrated (only what the repository's own validation record states; never inferred from a configured limit)

Nothing here changes a gain, a limit, a pin or a protection. Backup and restore move only host-side records (calibration, wiring inspections, saved network NAMES);
the operating limits are exported for reference and are never restored here, so restoring cannot loosen a protection.
"""
from __future__ import annotations

import re
import time
from typing import Any, Dict, List, Optional

from torqva.device import hardware_registry as hr
from torqva.device import calibration as cal

LIMITS_H = hr.REPO / "firmware" / "lib" / "torqva_core" / "safety" / "torqva_limits.h"
BACKUP_FORMAT = "torqva-hardware-config"
BACKUP_VERSION = 1


def motor_source_facts() -> Dict[str, Any]:
    """Controller and drive parameters as written in the firmware source."""
    def build() -> Dict[str, Any]:
        main = hr._read(hr.MAIN_CPP) or ""
        lim = hr._read(LIMITS_H) or ""
        num = lambda pat, text: (lambda m: float(m.group(1)) if m else None)(re.search(pat, text))     # noqa: E731
        ff12 = [(float(a), float(b)) for a, b in re.findall(r"cfg\.closed_loop\.ff_table\[\d+\]\s*=\s*\{([0-9.]+)f?,\s*([0-9.]+)f?\}", main)]
        ff20 = [(float(a), float(b)) for a, b in re.findall(r"cfg\.closed_loop\.ff_20v_table\[\d+\]\s*=\s*\{([0-9.]+)f?,\s*([0-9.]+)f?\}", main)]
        # The motor build overrides the compiled defaults (main.cpp, `lim.<name> = ...`): show the value that applies, not the default it replaces.
        mb = lambda name: next((v for v in (num(rf"\blim\.{name}\s*=\s*([0-9.]+)f?\s*;", main), num(rf"\bl\.{name}\s*=\s*([0-9.]+)f?\s*;", lim)) if v is not None), None)     # noqa: E731
        d = {
            "available": bool(main),
            "kp": num(r"cfg\.kp\s*=\s*([0-9.]+)f", main), "ki": num(r"cfg\.ki\s*=\s*([0-9.]+)f", main),
            "max_pi_trim_pct": num(r"max_pi_trim_pct\s*=\s*([0-9.]+)f", main), "v_nom_v": num(r"closed_loop\.v_nom_v\s*=\s*([0-9.]+)f", main),
            "v_nom_20v": num(r"closed_loop\.v_nom_20v\s*=\s*([0-9.]+)f", main), "v_profile_switch_v": num(r"v_profile_switch_v\s*=\s*([0-9.]+)f", main),
            "deadband_rpm": num(r"closed_loop\.deadband_rpm\s*=\s*([0-9.]+)f", main), "deadband_pct": num(r"closed_loop\.deadband_pct\s*=\s*([0-9.]+)f", main),
            "ff_table_12v": ff12, "ff_table_20v": ff20,
            "gain_scale_by_voltage": bool(re.search(r"gain_scale_by_voltage\s*=\s*true", main)),
            "ramp_pct_per_s": mb("ramp_pct_per_s"), "max_duty_pct": mb("max_duty_pct"),
            "volt_min_v": mb("volt_min_v"), "volt_max_v": mb("volt_max_v"),
            "heartbeat_timeout_ms": num(r"l\.heartbeat_timeout_ms\s*=\s*(\d+)", lim), "rpm_loss_duty_pct": num(r"l\.rpm_loss_duty_pct\s*=\s*([0-9.]+)f", lim),
            "rpm_loss_ms": next((v for v in (num(r"#define\s+HALL_FAULT_MS\s+(\d+)u?", hr._read(hr.CONFIG_PINS) or "") if "lim.rpm_loss_ms = HALL_FAULT_MS" in main else None, num(r"l\.rpm_loss_ms\s*=\s*(\d+)", lim)) if v is not None), None), "sensor_invalid_ms": num(r"l\.sensor_invalid_ms\s*=\s*(\d+)", lim),
            "sources": ["firmware/src/main.cpp", "firmware/lib/torqva_core/safety/torqva_limits.h"],
        }
        return d
    return hr._cached("motor", [hr.MAIN_CPP, LIMITS_H, hr.CONFIG_PINS], build)


def motor_config(snap: Dict[str, Any], limits: Optional[Dict[str, Any]], operating_config: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    from torqva.safety import operating_policy as op
    src = motor_source_facts()
    facts = hr.firmware_source_facts()
    live = bool(snap.get("handshake")) and snap.get("connection") == "CONNECTED"
    cfg = snap.get("config") or {}
    dev_limits = cfg.get("limits") if cfg.get("confirmed") else None
    rng = op.HARDWARE_INVENTORY_V12["operating_range"]
    ctl = snap.get("ctl") or {}
    mode = snap.get("operating_mode")
    section = lambda key, label, rated, firmware, effective, validated, note="": {"key": key, "label": label, "rated": rated, "firmware": firmware, "effective": effective, "validated": validated, "note": note}   # noqa: E731
    NA = {"value": None, "text": "not recorded in this repository"}
    rows = [
        section("model", "Motor", {"value": "RS-775 DC motor", "text": "docs/hardware/hardware.md calls it a 24 V RS-775; the manufacturer datasheet is not in the repository"}, {"value": None, "text": "n/a"}, None, NA),
        section("type", "Motor type and driver", {"value": "Brushed DC", "text": "RS-775 family"}, {"value": "BTS7960 / IBT-2 half-bridge, forward drive only", "text": "RPWM modulated, LPWM held LOW"}, None, NA),
        section("voltage", "Supply voltage", {"value": 24.0, "unit": "V", "text": "as documented; verify against the installed motor's label"}, {"value": [src.get("volt_min_v"), src.get("volt_max_v")], "unit": "V",
                "text": "window set by the motor build; stored and reported, but the current firmware source does not compare the measured voltage with it"},
                None if not dev_limits else {"value": [dev_limits.get("min_voltage_v"), dev_limits.get("max_voltage_v")], "unit": "V", "text": "limits confirmed by the device"},
                {"value": None, "text": "12 V sweep data exists in the repository's validation reports; a 20–24 V supply is not shown as validated here"}),
        section("rpm", "Speed range", NA, {"value": [rng["nominal_min_rpm"], rng["nominal_max_rpm"]], "unit": "rpm", "text": f"Regular 0–{rng['regular_max_rpm']:.0f}, Extended up to {rng['extended_max_rpm']:.0f}"},
                None if not live else {"value": mode, "text": f"operating mode {mode or 'not reported'}"},
                {"value": None, "text": "A configured limit is not a validated safe range. See docs/architecture/OPERATING_LIMITS.md for what has been demonstrated."}),
        section("pwm", "PWM frequency and resolution", NA, {"value": facts.get("pwm_freq_hz"), "unit": "Hz", "text": f"{facts.get('pwm_res_bits')}-bit"}, None, NA),
        section("duty", "PWM duty ceiling", NA, {"value": src.get("max_duty_pct"), "unit": "%", "text": "set by the motor build; the source applies no lower ceiling in either mode"},
                None if not live else {"value": snap.get("approved_max_duty_pct"), "unit": "%", "text": "as applied by the device for the current mode"},
                {"value": None, "text": "Above 70 % is not qualified on hardware (extended_pwm_qualified = false)"}),
        section("ramp", "Acceleration / deceleration", NA, {"value": src.get("ramp_pct_per_s"), "unit": "%/s", "text": "ramp up and down set by the motor build; SET_RAMP changes it at run time"},
                None if not live else {"value": [ (snap.get("values") or {}).get("ramp_up", {}) and (snap.get("values") or {}).get("ramp_up", {}).get("value"),
                                                  (snap.get("values") or {}).get("ramp_down", {}) and (snap.get("values") or {}).get("ramp_down", {}).get("value")], "unit": "%/s", "text": "ramp up / down reported by the device"}, NA),
        section("ppr", "Hall pulses per revolution", NA, {"value": facts.get("hall_pulses_per_rev"), "text": "HALL_PULSES_PER_REV, compile-time"}, None,
                {"value": None, "text": "not checked against a tachometer unless a Sensor Calibration record exists"}),
        section("shunt", "Current-sense shunt", NA, {"value": facts.get("shunt_ohm"), "unit": "Ω", "text": "TORQVA_SHUNT_OHM, compile-time; the source notes a planned swap to 0.05 Ω"}, None, NA),
    ]
    adv = {
        "pi": {"kp": src.get("kp"), "ki": src.get("ki"), "max_trim_pct": src.get("max_pi_trim_pct"), "gain_scale_by_voltage": src.get("gain_scale_by_voltage"),
               "deadband_rpm": src.get("deadband_rpm"), "deadband_pct": src.get("deadband_pct"), "source": "firmware/src/main.cpp (compile-time)"},
        "feedforward": {"table_12v": src.get("ff_table_12v"), "v_nom_v": src.get("v_nom_v"), "table_20v": src.get("ff_table_20v"), "v_nom_20v": src.get("v_nom_20v"), "switch_v": src.get("v_profile_switch_v"),
                        "note": "The 12 V points come from a physical sweep recorded in the repository; the 20 V profile is documented in the source as PROVISIONAL (scaled, not calibrated)."},
        "live_controller": None if not (live and ctl) else {"ff_pct": ctl.get("ff_pct"), "p_pct": ctl.get("p_pct"), "i_pct": ctl.get("i_pct"), "fresh": ctl.get("fresh"), "text": "contributions of the last controller step, from the device"},
    }
    prot = {
        "source": [{"name": "Heartbeat timeout", "value": src.get("heartbeat_timeout_ms"), "unit": "ms", "note": "compile-time; not evaluated: a lost host link does not stop the drive"},
                   {"name": "RPM-loss trip", "value": f"duty > {src.get('rpm_loss_duty_pct')} % with no Hall pulses for {src.get('rpm_loss_ms')} ms", "unit": "", "note": "compile-time; not evaluated"},
                   {"name": "Sensor-invalid stop", "value": src.get("sensor_invalid_ms"), "unit": "ms", "note": "compile-time; not evaluated"}],
        "operating_limits": {"approved_record": operating_config, "device_confirmed": dev_limits, "confirmed": bool(cfg.get("confirmed")),
                             "note": "Operator-approved limits are changed in the Limits panel below, not here. This page never changes them."},
        "panel_limits": limits,
        "effective_text": "The current firmware source stores and reports these values but evaluates no protective trip: no limit here stops the motor (docs/architecture/OPERATING_LIMITS.md).",
    }
    return {"live": live, "rows": rows, "advanced": adv, "protections": prot, "sources": {"firmware": src.get("sources"), "docs": ["docs/architecture/OPERATING_LIMITS.md", "docs/hardware/hardware.md"]},
            "needs_firmware": [n for n in NEEDS_FIRMWARE if n["area"] in ("Motor controller", "Hall sensor", "Current sense", "Physical emergency stop")],
            "not_verified": ["The values running on the board (the device reports its accepted limits, not its compiled constants).", "Any statement of a safe operating range beyond what the validation reports record."]}


# What an operator might expect to configure but the firmware cannot do today. Each line names the missing firmware capability; none is offered as a control.
# ``test_needs_firmware_list_names_only_commands_the_firmware_lacks`` checks the list against the firmware's command table.
NEEDS_FIRMWARE: List[Dict[str, str]] = [
    {"area": "OLED display", "wanted": "Display test, brightness, contrast or content settings", "needs": "A display command and a display-health report; today the display is output only"},
    {"area": "Indicator LEDs", "wanted": "LED test or brightness", "needs": "An LED test command that cannot interfere with sensor-health indication"},
    {"area": "Buzzer", "wanted": "Buzzer test", "needs": "A buzzer test command; a setting that could silence a fault alarm must never be added"},
    {"area": "RC522 reader", "wanted": "Show the chip version value, antenna gain, or a read test", "needs": "Reporting the VersionReg value and a reader-test command; today only pass or fail is reported"},
    {"area": "INMP441 microphone", "wanted": "Gain, sample-rate or window settings, calibrated sound level", "needs": "A microphone configuration command; a calibrated level (dB SPL) also needs an acoustic reference"},
    {"area": "Motor controller", "wanted": "Change controller gains, feed-forward or the PWM frequency at run time", "needs": "A gain command with authentication and range limits; today these are compile-time values"},
    {"area": "Hall sensor", "wanted": "Set pulses per revolution from the page", "needs": "A runtime pulses-per-revolution command; today it is compile-time"},
    {"area": "Current sense", "wanted": "Set the shunt resistance from the page", "needs": "A runtime shunt setting; today it is compile-time and the INA219 is calibrated for it at start-up"},
    {"area": "Physical emergency stop", "wanted": "Configure a hardware E-stop input or motor relay", "needs": "Hardware that is not fitted (the emergency-stop input and the motor relay are unconfigured in the pin map); the software stop command needs a working link and is not a physical emergency stop"},
]
# The command types the firmware accepts (firmware/lib/torqva_core/communication/protocol.cpp). Configuration of the items above would need a new entry here, not a page change.
# RUN_TEST and ABORT_TEST belong to the motor-energising Diagnostic Workflow (the start gate treats RUN_TEST like START), so they are not a non-motion hardware test and the
# Hardware Manager does not send them. REQUEST_RAW_BURST asks for a raw vibration burst (the core accepts it and does nothing: the vibration task that would answer is not implemented in that layer), so it configures nothing.
FIRMWARE_COMMANDS = ("HEARTBEAT", "SET_SPEED", "SET_PWM", "SET_RAMP", "STOP", "START", "RESET_ESTOP", "RFID_ENROLL", "RFID_REMOVE", "SET_OPMODE", "RUN_TEST", "ABORT_TEST", "REQUEST_RAW_BURST")


def peripheral_config(snap: Dict[str, Any], inventory: Dict[str, Any]) -> Dict[str, Any]:
    """Read-only facts about the display, LEDs and buzzer. The firmware exposes no setting and no test command for them, so none is offered."""
    items = {i["id"]: i for i in inventory["items"]}
    leds = snap.get("sensor_health_leds")
    names = ["Hall (LED1)", "Temperature (LED2)", "Accelerometer (LED3)", "INA219 (LED4)", "Microphone (LED5)"]
    word = {0: "off (untested)", 1: "OK", 2: "fault"}
    return {
        "needs_firmware": NEEDS_FIRMWARE,
        "rfid": {"state": items["rc522"]["state_label"], "evidence": items["rc522"]["evidence"], "health": (snap.get("rfid") or {}).get("health")},
        "oled": {"component": items["sh1106"]["name"], "model": "SH1106", "resolution": "128×64", "interface": "software I²C", "pins": items["sh1106"]["pins"],
                 "state": items["sh1106"]["state_label"], "detail": "Shows connection, speed and fault state. The firmware reports no display health and has no refresh, brightness or content setting, so none is offered.",
                 "test": "No display test command exists in the firmware; a non-motion test cannot be sent."},
        "leds": {"mirror": None if not isinstance(leds, (list, tuple)) else [{"name": n, "state": word.get(int(v), str(v)), "value": int(v)} for n, v in zip(names, leds)],
                 "meanings": [{"name": "Off / dark", "text": "sensor untested or the firmware has not started it"}, {"name": "Steady on", "text": "sensor OK"}, {"name": "Blinking / fault pattern", "text": "sensor fault (drive_health_led)"}],
                 "pins": items["leds"]["pins"], "test": "No LED test command exists in the firmware. The mirror above shows what the firmware commands each LED to show; it cannot see whether an LED is fitted."},
        "buzzer": {"pins": items["buzzer"]["pins"], "meaning": "2 s beep on a new sensor fault. It also sounds while the firmware reports a latched trip, which the current source never does", "protective": True,
                   "settings": "None. Notification behaviour is compiled in, and no setting can silence it.", "test": "No buzzer test command exists in the firmware."},
    }


# --------------------------------------------------------------------------------------------------------------------------------------------------
# Backup / restore
# --------------------------------------------------------------------------------------------------------------------------------------------------
def make_backup(snap: Dict[str, Any], watch: Any, calibration: Any, saved_ssids: List[str], limits: Optional[Dict[str, Any]], now: Optional[float] = None) -> Dict[str, Any]:
    """A host-side configuration record. Contains no password, key, token, certificate or RFID tag data."""
    from torqva.device.hardware_watch import pin_signature
    facts = hr.firmware_source_facts()
    return {
        "format": BACKUP_FORMAT, "version": BACKUP_VERSION, "created_unix": time.time() if now is None else now,
        "device": {"device_id": snap.get("device_id") if snap.get("handshake") else None, "firmware": snap.get("firmware") if snap.get("handshake") else None, "wiring_id": snap.get("wiring_id") if snap.get("handshake") else None},
        "compatibility": {"pin_signature": pin_signature(), "source_firmware": facts.get("fw_version"), "source_wiring_id": facts.get("wiring_id"), "components": [c["id"] for c in hr.CATALOG],
                          "channels": sorted(cal.CHANNELS)},
        "hardware": {"wiring_inspections": watch.attestations()},
        "calibration": calibration.snapshot(),
        "peripherals": {"note": "No peripheral setting is stored: the firmware exposes none. Registered RFID cards stay on the device and are not exported."},
        "saved_networks": {"ssids": sorted(saved_ssids), "note": "Names only. Wi-Fi passwords are never exported."},
        "reference_only": {"operating_limits": limits, "note": "Operating limits are exported for reference and are not restored here: a restore must never change a protection."},
        "excluded": ["Wi-Fi passwords", "device authentication keys and sessions", "API tokens", "TLS and signing keys", "RFID card data"],
    }


def plan_restore(doc: Any, snap: Dict[str, Any], current_signature: str) -> Dict[str, Any]:
    """Decide, per section, what a backup can safely restore here. Pure; changes nothing."""
    problems: List[str] = []
    if not isinstance(doc, dict) or doc.get("format") != BACKUP_FORMAT:
        return {"valid": False, "problems": ["this is not a TORQVA hardware configuration backup"], "sections": {}}
    if doc.get("version") != BACKUP_VERSION:
        return {"valid": False, "problems": [f"backup version {doc.get('version')!r} is not supported (this build reads version {BACKUP_VERSION})"], "sections": {}}
    comp = doc.get("compatibility") or {}
    sections: Dict[str, Any] = {}
    same_pins = comp.get("pin_signature") == current_signature
    dev_now = snap.get("device_id") if snap.get("handshake") else None
    dev_then = (doc.get("device") or {}).get("device_id")
    same_dev = (dev_now is None or dev_then is None or dev_now == dev_then)
    ins = (doc.get("hardware") or {}).get("wiring_inspections") or {}
    sections["wiring_inspections"] = {"count": len(ins), "applicable": bool(ins) and same_pins,
                                      "reason": None if (not ins or same_pins) else "the pin table has changed since the backup, so the inspections no longer describe this wiring"}
    chans = doc.get("calibration") or {}
    ok_ch, skipped = [], []
    for ch, b in chans.items():
        if ch not in cal.CHANNELS:
            skipped.append({"channel": ch, "reason": "unknown calibration channel in this build"})
            continue
        if not isinstance(b, dict) or not b.get("history"):
            continue
        rec = next((r for r in b["history"] if r.get("id") == b.get("active")), None)
        if rec is None:
            continue
        if not same_dev:
            skipped.append({"channel": ch, "reason": f"recorded for {dev_then}, this device is {dev_now}"})
        elif not same_pins:
            skipped.append({"channel": ch, "reason": "the pin table changed since this calibration was recorded"})
        else:
            ok_ch.append(ch)
    sections["calibration"] = {"applicable_channels": ok_ch, "skipped": skipped, "applicable": bool(ok_ch)}
    sections["saved_networks"] = {"ssids": (doc.get("saved_networks") or {}).get("ssids") or [], "applicable": False, "reason": "network names are kept for reference; add a network with its password in Connections"}
    sections["operating_limits"] = {"applicable": False, "reason": "never restored from a backup; change protections only in the Limits panel"}
    return {"valid": True, "problems": problems, "sections": sections, "device_matches": same_dev, "pin_table_matches": same_pins,
            "warning": "Restoring keeps every existing calibration for the listed channels in history and activates the backup's record as a new entry. Nothing else is overwritten."}


def apply_restore(doc: Dict[str, Any], plan: Dict[str, Any], watch: Any, calibration: Any, user: str) -> Dict[str, Any]:
    """Apply only what ``plan_restore`` marked applicable. Returns what changed."""
    done: Dict[str, Any] = {"calibration": [], "wiring_inspections": 0}
    chans = doc.get("calibration") or {}
    for ch in plan["sections"]["calibration"]["applicable_channels"]:
        b = chans[ch]
        rec = next(r for r in b["history"] if r.get("id") == b.get("active"))
        with calibration._lock:
            bucket = calibration._bucket(ch)
            new = {**rec, "id": __import__("uuid").uuid4().hex[:12], "at": time.time(), "by": user, "action": "restored_from_backup", "restored_from": rec.get("id"), "superseded_at": None}
            for r in bucket["history"]:
                if r["id"] == bucket["active"]:
                    r["superseded_at"] = new["at"]
            bucket["history"].append(new)
            bucket["active"] = new["id"]
            del bucket["history"][:-cal.MAX_HISTORY]
            calibration._save()
        done["calibration"].append(ch)
    if plan["sections"]["wiring_inspections"]["applicable"]:
        for cid, rec in ((doc.get("hardware") or {}).get("wiring_inspections") or {}).items():
            if cid in {c["id"] for c in hr.CATALOG} and cid != "esp32" and isinstance(rec, dict):
                watch.attest(cid, user, f"restored from backup (originally {rec.get('by')}): {rec.get('note') or ''}".strip(), rec.get("wiring_id"))
                done["wiring_inspections"] += 1
    return done
