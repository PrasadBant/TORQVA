"""Authoritative two-tier operating envelope (0-2400 RPM regular, 2400-3000 RPM extended), PWM policy, and updated v12 hardware inventory."""

from dataclasses import dataclass
import math
from typing import Any, Dict, Optional

# Authoritative RS-775 + ESP32-S3 N16R8 two-tier operating-range & PWM policy
REGULAR_RPM_MIN = 0.0
REGULAR_RPM_MAX = 2400.0
EXTENDED_RPM_MIN = 2400.0
EXTENDED_RPM_MAX = 3000.0
NOMINAL_RPM_MIN = 0.0
NOMINAL_RPM_MAX = 3000.0
EFFECTIVE_PWM_LIMIT_PCT = 70.0   # REGULAR-mode (validated) duty cap; EXTENDED lifts it to EXTENDED_PWM_CANDIDATE_MAX_PCT (firmware 3.3.2)
LOW_RPM_MAX = 1100.0             # running below this = LOW (display WARNING only; never gates the motor)
NORMAL_RPM_MAX = 2000.0          # running above this = CRITICAL (display only)
EXTENDED_PWM_CANDIDATE_MIN_PCT = 80.0
EXTENDED_PWM_CANDIDATE_MAX_PCT = 100.0

RFID_DEFAULT_TARGET_RPM = 1500.0
REQUESTED_SPEED_DEFAULT_MAX_RPM = EXTENDED_RPM_MAX
EXTENDED_MEASUREMENT_MAX_RPM = 30000.0
HALL_NOISE_FLOOR_RPM = 24000.0
HALL_MIN_PERIOD_US = 2500
NOMINAL_MAX_PULSE_PERIOD_US = 20000.0   # informational at 3000 RPM / 1 PPR — NOT a hard rejection floor
HALL_PULSES_PER_REV = 1
OVERSPEED_WARN_RPM = 3150.0
OVERSPEED_PROTECT_RPM = 3600.0

MIC_SAMPLE_RATE_HZ = 16000
MIC_WINDOW_SAMPLES = 1024
SHUNT_OHM_DEFAULT = 0.1

PHYSICAL_RELATIONSHIP_FINDINGS: Dict[str, Any] = {
    "bus_voltage_sag_v": {
        "unloaded_v": 13.4,
        "load_0_8a_v": 11.5,
        "load_1_6a_v": 9.4,
        "observed_range_v": [9.38, 13.4],
    },
    "path_resistance_ohm_approx": [2.1, 2.7],
    "measured_benchmarks": {
        "at_70pct_11_54v_rpm": 2152.0,
        "at_97_8pct_9_38v_rpm_range": [2358.0, 2373.0],
        "best_12v_at_70pct_rpm": 2730.0,
    },
    "why_pwm_does_not_guarantee_rpm": (
        "70% PWM does not always achieve 2400 RPM (~2152 RPM @ 70% / 11.54 V, up to ~2730 RPM best 12 V) "
        "and 100% PWM does not guarantee 3000 RPM (~2358-2373 RPM @ 97.8% / 9.38 V) because bus voltage "
        "sags across PSU and wiring path resistance (R_path ~2.1-2.7 ohm) as load current rises; reaching "
        "2400-3000 RPM reliably requires a validated >=20 V / >=3 A supply and qualified RS-775 motor, "
        "BTS7960 driver thermal, and current shunt ratings."
    ),
}


def classify_rpm_zone(rpm: Optional[float]) -> str:
    """Classify shaft speed into REGULAR, EXTENDED, OVERSPEED_WARN, or CRITICAL_OVERSPEED."""
    if rpm is None:
        return "UNKNOWN"
    try:
        val = float(rpm)
    except (TypeError, ValueError):
        return "UNKNOWN"
    if not math.isfinite(val):
        return "UNKNOWN"
    if val <= REGULAR_RPM_MAX:
        return "REGULAR"
    if val <= EXTENDED_RPM_MAX:
        return "EXTENDED"
    if val < OVERSPEED_PROTECT_RPM:
        return "OVERSPEED_WARN"
    return "CRITICAL_OVERSPEED"


OPERATING_MODES = ("REGULAR", "EXTENDED")
DEFAULT_OPERATING_MODE = "REGULAR"
PWM_OPTIONS_REGULAR_PCT = [0, 10, 20, 30, 40, 50, 60, 70]
PWM_OPTIONS_EXTENDED_PCT = PWM_OPTIONS_REGULAR_PCT + [80, 90, 100]


def normalize_operating_mode(mode: Any) -> str:
    """Unknown or missing mode is REGULAR (the boot default), never EXTENDED."""
    return mode if mode in OPERATING_MODES else DEFAULT_OPERATING_MODE


def mode_limits(mode: Any) -> Dict[str, Any]:
    """Per-mode capability. pwm_capability_pct is what the mode may OFFER; effective_pwm_limit_pct is the validated cap that is actually applied."""
    m = normalize_operating_mode(mode)
    ext = m == "EXTENDED"
    cap = pwm_cap_for_mode(m)
    return {
        "operating_mode": m,
        "mode_max_rpm": EXTENDED_RPM_MAX if ext else REGULAR_RPM_MAX,
        "regular_rpm_range": [REGULAR_RPM_MIN, REGULAR_RPM_MAX],
        "extended_rpm_range": [REGULAR_RPM_MIN, EXTENDED_RPM_MAX],
        "pwm_capability_pct": cap,
        "pwm_options_pct": list(PWM_OPTIONS_EXTENDED_PCT if ext else PWM_OPTIONS_REGULAR_PCT),
        "effective_pwm_limit_pct": cap,
        "pwm_capability_note": ("Extended mode: duty up to 100%" if ext else f"Regular mode: duty limited to {cap:.0f}% (validated limit)"),
    }


def pwm_cap_for_mode(mode: Any) -> float:
    """REGULAR 70% (validated), EXTENDED 100% (firmware lim.max_duty_pct follows SET_OPMODE). Unknown mode = REGULAR."""
    return EXTENDED_PWM_CANDIDATE_MAX_PCT if normalize_operating_mode(mode) == "EXTENDED" else EFFECTIVE_PWM_LIMIT_PCT


def clamp_pwm_request(duty_pct: float, mode: Any = None) -> "tuple[float, Optional[str]]":
    """Apply the mode's duty ceiling (mode None/unknown = REGULAR). Returns (applied, honest note or None). Never raises the limit."""
    cap = pwm_cap_for_mode(mode)
    if duty_pct > cap:
        m = normalize_operating_mode(mode)
        return cap, f"requested {duty_pct:g}% PWM; {m} mode limit is {cap:.0f}%: applied {cap:.0f}%"
    return duty_pct, None


HARDWARE_INVENTORY_V12: Dict[str, Any] = {
    "board": "ESP32-S3 N16R8",
    "motor": "RS-775 DC Motor",
    "driver": "BTS7960 / IBT-2 (forward drive RPWM; LPWM LOW)",
    "operating_range": {
        "nominal_min_rpm": NOMINAL_RPM_MIN,
        "nominal_max_rpm": NOMINAL_RPM_MAX,
        "regular_min_rpm": REGULAR_RPM_MIN,
        "regular_max_rpm": REGULAR_RPM_MAX,
        "extended_min_rpm": EXTENDED_RPM_MIN,
        "extended_max_rpm": EXTENDED_RPM_MAX,
        "effective_pwm_limit_pct": EFFECTIVE_PWM_LIMIT_PCT,
        "extended_pwm_candidate_min_pct": EXTENDED_PWM_CANDIDATE_MIN_PCT,
        "extended_pwm_candidate_max_pct": EXTENDED_PWM_CANDIDATE_MAX_PCT,
        "extended_pwm_qualified": False,
        "tiers": {
            "regular": {
                "min_rpm": REGULAR_RPM_MIN,
                "max_rpm": REGULAR_RPM_MAX,
                "label": "0-2400 RPM (Regular)",
            },
            "extended": {
                "min_rpm": EXTENDED_RPM_MIN,
                "max_rpm": EXTENDED_RPM_MAX,
                "label": "2400-3000 RPM (Extended)",
            },
        },
        "pwm_policy": {
            "effective_limit_pct": EFFECTIVE_PWM_LIMIT_PCT,
            "extended_candidate_min_pct": EXTENDED_PWM_CANDIDATE_MIN_PCT,
            "extended_candidate_max_pct": EXTENDED_PWM_CANDIDATE_MAX_PCT,
            "extended_candidate_qualified": False,
            "qualification_requirements": (
                "80-100% PWM is a candidate only after hardware qualification: validated >=20 V / >=3 A supply, "
                "confirmed RS-775 motor & BTS7960 thermal ratings, DC-link bulk capacitance keeping transients <24.0 V, "
                "and 0.05 ohm shunt upgrade if load current exceeds 3.2 A."
            ),
        },
        "physical_findings": PHYSICAL_RELATIONSHIP_FINDINGS,
        "rfid_default_target_rpm": RFID_DEFAULT_TARGET_RPM,
        "requested_speed_max_rpm": REQUESTED_SPEED_DEFAULT_MAX_RPM,
        "valid_measurement_max_rpm": EXTENDED_MEASUREMENT_MAX_RPM,
        "hall_noise_floor_rpm": HALL_NOISE_FLOOR_RPM,
        "hall_min_period_us": HALL_MIN_PERIOD_US,
        "overspeed_warn_rpm": OVERSPEED_WARN_RPM,
        "overspeed_protect_rpm": OVERSPEED_PROTECT_RPM,
        "pulses_per_rev": HALL_PULSES_PER_REV,
    },
    "sensors": [
        {"id": "hall", "name": "A3144 Hall-Effect RPM", "gpio": "GPIO 9", "led": "LED1 (GPIO 10)", "bus": "Interrupt (1 PPR nominal)"},
        {"id": "temp", "name": "DS18B20 Housing Temp", "gpio": "GPIO 6", "led": "LED2 (GPIO 11)", "bus": "OneWire"},
        {"id": "accel", "name": "ADXL345 Accelerometer", "gpio": "SDA 16 / SCL 17", "led": "LED3 (GPIO 12)", "bus": "I2C Bus 0 (0x53)"},
        {"id": "ina219", "name": "INA219 Voltage & Current", "gpio": "SDA 7 / SCL 8", "led": "LED4 (GPIO 13)", "bus": "I2C Bus 1 (0x40)"},
        {"id": "mic", "name": "INMP441 Digital Microphone", "gpio": "BCLK 47 / WS 48 / SD 46", "led": "LED5 (GPIO 42)", "bus": "I2S (16 kHz, 1024-sample window, L/R=GND, 3.3 V)"},
    ],
    "peripherals": [
        {"id": "rfid", "name": "RC522 RFID Reader", "gpio": "SS 1 / SCK 2 / MOSI 3 / MISO 40 / RST 41", "bus": "SPI"},
        {"id": "oled", "name": "SH1106 128x64 OLED", "gpio": "SDA 4 / SCL 5", "bus": "SW I2C"},
        {"id": "buzzer", "name": "Alert Buzzer (2s sensor fault)", "gpio": "GPIO 14", "bus": "Digital Out"},
        {"id": "driver", "name": "BTS7960 Motor Driver", "gpio": "R_EN 18 / L_EN 21 / RPWM 38 / LPWM 39", "bus": "20 kHz PWM (LPWM LOW)"},
    ],
    "notes": [
        "GPIO 15 intentionally unused",
        "RGB LED disabled (GPIO 48 used by INMP441 WS)",
        "GPIO 3 (RFID MOSI) & GPIO 46 (INMP441 SD) verified electrically compatible strapping assignments",
    ],
}


@dataclass
class PhysicalControlPolicy:
    """Direct physical START / speed policy without interlocks or motion blockers."""
    physical_control_enabled: bool = True
    max_duty_pct: Optional[float] = 100.0
    max_rpm: Optional[float] = NOMINAL_RPM_MAX     # verified operating range; never the 30000 sensor ceiling
