"""The one hardware registry: what TORQVA's rig is made of, where each part is wired, and what is actually known about it right now.

Three layers, kept apart on purpose:

1. SOURCE FACTS: GPIO numbers come from the firmware source (``firmware/lib/torqva_core/drivers/pinmap.h``, the only file that defines a pin), the module
   restrictions from the same file, the I2C addresses and shunt value from the firmware source. They are parsed here, never copied, so they cannot drift.
   If the source is not on disk the pins are reported as unknown; nothing is invented.
2. THE CATALOG: the fitted components (names, bus, protocol, detection method, driver, measurements, calibration applicability). Static engineering facts
   with a ``source`` for each one.
3. LIVE EVIDENCE: ``evaluate_inventory`` turns one device snapshot into a state per component, using only what the firmware reports (the five sensor-health
   states, the RC522 probe, valid/invalid/stale readings). A configured output pin proves nothing about the part behind it, a responding I2C part is not an
   identified model, a stationary shaft is not a Hall fault, and a device that stopped talking makes its parts STALE, never removed.

Nothing here drives hardware, probes a bus or opens a port.
"""
from __future__ import annotations

import copy
import csv
import hashlib
import io
import json
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO = Path(__file__).resolve().parents[3]
PINMAP = REPO / "firmware" / "lib" / "torqva_core" / "drivers" / "pinmap.h"
CONFIG_PINS = REPO / "firmware" / "src" / "drivers" / "config_pins.h"
MAIN_CPP = REPO / "firmware" / "src" / "main.cpp"
ADXL_H = REPO / "firmware" / "lib" / "torqva_core" / "drivers" / "adxl345.h"

UNCONFIGURED = -1

# --------------------------------------------------------------------------------------------------------------------------------------------------
# 1. Source facts
# --------------------------------------------------------------------------------------------------------------------------------------------------
_CONSTEXPR = re.compile(r"constexpr\s+int\s+([A-Z0-9_]+)\s*=\s*(-?\d+|UNCONFIGURED)\s*;")
_KPIN = re.compile(r'\{"([A-Z0-9_]+)",\s*([A-Z0-9_]+),\s*"([a-z0-9_]+)",\s*(true|false)\}')
_cache: Dict[str, Tuple[float, Any]] = {}


def _read(path: Path) -> Optional[str]:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return -1.0


def _cached(key: str, paths: List[Path], build):
    stamp = sum(_mtime(p) for p in paths)
    hit = _cache.get(key)
    if hit and hit[0] == stamp:
        return hit[1]
    value = build()
    _cache[key] = (stamp, value)
    return value


def _predicate_numbers(src: str, name: str) -> Dict[str, Any]:
    """The GPIO numbers a pinmap predicate (`gpio_unavailable_on_n16r8`, `gpio_is_strapping_pin`) names, read from its body."""
    m = re.search(r"inline bool %s\(int g\)\s*\{(.*?)\n\}" % re.escape(name), src, re.S)
    body = m.group(1) if m else ""
    singles = {int(x) for x in re.findall(r"g\s*==\s*(\d+)", body)}
    ranges = [(int(a), int(b)) for a, b in re.findall(r"g\s*>=\s*(\d+)\s*&&\s*g\s*<=\s*(\d+)", body)]
    return {"singles": singles, "ranges": ranges, "found": bool(m)}


def _in(g: int, spec: Dict[str, Any]) -> bool:
    return g in spec["singles"] or any(a <= g <= b for a, b in spec["ranges"])


def pin_source() -> Dict[str, Any]:
    """Pin facts parsed from the firmware source. ``available`` is False when the source is not on disk (every pin is then unknown)."""
    def build() -> Dict[str, Any]:
        src = _read(PINMAP)
        if not src:
            return {"available": False, "pins": [], "by_name": {}, "unavailable_spec": None, "strap_spec": None, "path": "firmware/lib/torqva_core/drivers/pinmap.h"}
        consts: Dict[str, int] = {}
        for name, val in _CONSTEXPR.findall(src):
            consts[name] = UNCONFIGURED if val == "UNCONFIGURED" else int(val)
        pins = []
        for name, gref, group, req in _KPIN.findall(src):
            gpio = consts.get(gref, UNCONFIGURED)
            pins.append({"name": name, "gpio": gpio, "group": group, "required": req == "true"})
        return {"available": True, "path": "firmware/lib/torqva_core/drivers/pinmap.h", "pins": pins, "by_name": {p["name"]: p for p in pins},
                "constants": consts, "unavailable_spec": _predicate_numbers(src, "gpio_unavailable_on_n16r8"),
                "strap_spec": _predicate_numbers(src, "gpio_is_strapping_pin"),
                "conditional_strap_spec": _predicate_numbers(src, "gpio_is_conditional_strap"),
                "unused_intentional": consts.get("UNUSED_GPIO_INTENTIONAL")}
    return _cached("pins", [PINMAP], build)


def firmware_source_facts() -> Dict[str, Any]:
    """Version, wiring id, shunt value and bus addresses as written in the firmware source (what the NEXT build would contain)."""
    def build() -> Dict[str, Any]:
        cp = _read(CONFIG_PINS) or ""
        main = _read(MAIN_CPP) or ""
        adxl = _read(ADXL_H) or ""
        def grab(pattern: str, text: str) -> Optional[str]:
            m = re.search(pattern, text)
            return m.group(1) if m else None
        shunt = grab(r"#define\s+TORQVA_SHUNT_OHM\s+([0-9.]+)f?", cp)
        pulses = grab(r"#define\s+HALL_PULSES_PER_REV\s+([0-9.]+)f?", cp)
        pwm_hz = grab(r"#define\s+PWM_FREQ_HZ\s+(\d+)", cp)
        pwm_bits = grab(r"#define\s+PWM_RES_BITS\s+(\d+)", cp)
        return {
            "available": bool(cp), "fw_version": grab(r'#define\s+TORQVA_FW_VERSION\s+"([^"]+)"', cp), "wiring_id": grab(r'#define\s+TORQVA_WIRING_ID\s+"([^"]+)"', cp),
            "shunt_ohm": float(shunt) if shunt else None, "hall_pulses_per_rev": float(pulses) if pulses else None,
            "pwm_freq_hz": int(pwm_hz) if pwm_hz else None, "pwm_res_bits": int(pwm_bits) if pwm_bits else None,
            "ina219_addr": grab(r"#define\s+TORQVA_INA219_ADDR\s+(0x[0-9A-Fa-f]+)", main), "adxl345_addr": grab(r"ADXL345_I2C_ADDR\s*=\s*(0x[0-9A-Fa-f]+)", adxl),
            "sources": ["firmware/src/drivers/config_pins.h", "firmware/src/main.cpp", "firmware/lib/torqva_core/drivers/adxl345.h"],
        }
    return _cached("fwsrc", [CONFIG_PINS, MAIN_CPP, ADXL_H], build)


# --------------------------------------------------------------------------------------------------------------------------------------------------
# 2. Catalog
# --------------------------------------------------------------------------------------------------------------------------------------------------
# Signal classes drive the wiring colours AND a text/shape marker in the UI (never colour alone).
SIGNAL_CLASSES = {
    "i2c": "I²C bus", "spi": "SPI bus", "i2s": "I²S audio", "onewire": "1-Wire", "pwm": "Motor drive (PWM / enable)", "pulse": "Pulse input", "gpio_out": "Indicator output",
}

# Pin NAMES refer to the firmware table (pinmap.h kPins); the GPIO number is looked up there, never written here.
CATALOG: List[Dict[str, Any]] = [
    {"id": "esp32", "name": "ESP32-S3 N16R8 controller", "short": "ESP32-S3", "kind": "controller", "group": "Controller",
     "detail": "Dual-core MCU module, 16 MB flash, 8 MB octal PSRAM. The development board carrying it is NOT confirmed (docs/hardware/TORQVA_HARDWARE_READINESS.md).",
     "protocol": "UART0 via USB-serial bridge, or native USB; Wi-Fi", "signals": [], "detection": "Authenticated TORQVA status frame (handshake) with a device id.",
     "driver": "firmware/src/main.cpp", "measures": [], "calibration": None, "output_only": False},
    {"id": "motor", "name": "RS-775 DC motor", "short": "RS-775", "kind": "actuator", "group": "Motor and drive",
     "detail": "Brushed DC motor driven through the BTS7960 half-bridges. Its presence is inferred from drive current and speed feedback only while it runs; nothing here starts it.",
     "protocol": "Motor terminals (no logic pins)", "signals": [], "detection": "Not detectable without driving it. Current and speed feedback exist only while it runs.",
     "driver": "firmware/lib/torqva_core/control", "measures": [], "calibration": None, "output_only": True},
    {"id": "bts7960", "name": "BTS7960 motor driver", "short": "BTS7960", "kind": "actuator", "group": "Motor and drive",
     "detail": "H-bridge module used for forward drive (RPWM modulated, LPWM held LOW). The firmware never reads anything back from it.",
     "protocol": "GPIO enable + 20 kHz PWM", "bus": None, "address": None,
     "signals": [("R_EN", "R_EN", "out", "pwm"), ("L_EN", "L_EN", "out", "pwm"), ("RPWM", "RPWM", "out", "pwm"), ("LPWM", "LPWM", "out", "pwm")],
     "detection": "Output only. A configured pin does not prove a driver is connected; it cannot be verified without driving the motor, which a hardware check never does.",
     "driver": "firmware/src/main.cpp (LEDC PWM)", "measures": [], "calibration": None, "output_only": True},
    {"id": "a3144", "name": "A3144 Hall speed sensor", "short": "A3144", "kind": "sensor", "group": "Sensors",
     "detail": "Open-collector Hall switch giving pulses per shaft revolution. Speed is derived from the pulse period.",
     "protocol": "Pulse input (interrupt)", "bus": None, "address": None, "signals": [("OUT", "HALL_INPUT", "in", "pulse")],
     "detection": "Pulse-signal validation. A stationary shaft gives no pulses, so no signal while stopped is NOT a fault; the firmware flags a fault only after 3 s of drive with no pulse.",
     "driver": "firmware/src/main.cpp (GPIO interrupt)", "measures": [("rpm", "Shaft speed", "rpm")],
     "calibration": {"kind": "ppr_rpm", "label": "Pulses per revolution and RPM against a tachometer", "where": "compile-time constant HALL_PULSES_PER_REV in firmware/src/drivers/config_pins.h"},
     "health_index": 0, "status_keys": ["rpm"], "output_only": False,
     "electrical": "Datasheet: A3144 supply 4.5–24 V, open-collector output. The ESP32-S3 GPIO is 3.3 V and not 5 V tolerant; the source does not record which rail the pull-up uses."},
    {"id": "ina219", "name": "INA219 voltage and current sensor", "short": "INA219", "kind": "sensor", "group": "Sensors",
     "detail": "High-side shunt monitor on its own I²C bus. Gives DC bus voltage and motor current.",
     "protocol": "I²C (hardware bus 1)", "bus": "ina_i2c1", "address_key": "ina219_addr",
     "signals": [("SDA", "INA_SDA", "bidir", "i2c"), ("SCL", "INA_SCL", "out", "i2c")],
     "detection": "I²C acknowledge plus valid readings. The INA219 has no model-identification register, so a responding device is not proof of the exact part.",
     "driver": "Adafruit INA219 library", "measures": [("voltage", "DC bus voltage", "V"), ("current", "Motor current", "A"), ("power", "Motor power", "W")],
     "calibration": {"kind": "ina219", "label": "Voltage and current against a reference meter", "where": "host-side correction; the shunt value TORQVA_SHUNT_OHM is a compile-time constant"},
     "health_index": 3, "status_keys": ["voltage", "current"], "output_only": False,
     "electrical": "Datasheet: INA219 bus-voltage input range 0–26 V."},
    {"id": "ds18b20", "name": "DS18B20 temperature sensor", "short": "DS18B20", "kind": "sensor", "group": "Sensors",
     "detail": "1-Wire digital thermometer on the motor housing.",
     "protocol": "1-Wire", "bus": "onewire", "address": None, "signals": [("DQ", "TEMP_DATA", "bidir", "onewire")],
     "detection": "1-Wire search with CRC validation of the 64-bit ROM id; a ROM id that differs from the configured one is reported as an unknown device.",
     "driver": "OneWire + DallasTemperature libraries", "measures": [("housing", "Motor housing temperature", "°C")],
     "calibration": {"kind": "offset", "label": "Temperature offset against a reference thermometer", "where": "host-side correction"},
     "health_index": 1, "status_keys": ["housing"], "output_only": False},
    {"id": "adxl345", "name": "ADXL345 accelerometer", "short": "ADXL345", "kind": "sensor", "group": "Sensors",
     "detail": "3-axis accelerometer on its own I²C bus. Source of the vibration analysis.",
     "protocol": "I²C (hardware bus 0)", "bus": "adxl_i2c0", "address_key": "adxl345_addr",
     "signals": [("SDA", "ADXL_SDA", "bidir", "i2c"), ("SCL", "ADXL_SCL", "out", "i2c")],
     "detection": "I²C acknowledge and the DEVID register (0xE5). The firmware starts the sensor only when DEVID matches, so a valid stream is identified by register.",
     "driver": "firmware/lib/torqva_core/drivers/adxl345.cpp", "measures": [("acceleration", "Acceleration", "g"), ("vibration_rms", "Vibration RMS", "g")],
     "calibration": {"kind": "adxl345", "label": "Axis offsets and scale from known orientations", "where": "host-side correction"},
     "health_index": 2, "status_keys": ["acceleration", "vibration_rms"], "output_only": False,
     "electrical": "Source: SDO is strapped to GND (address 0x53); 0x1D if SDO is high."},
    {"id": "inmp441", "name": "INMP441 microphone", "short": "INMP441", "kind": "sensor", "group": "Sensors",
     "detail": "I²S MEMS microphone (3.3 V, L/R = GND). Feeds the acoustic features and the Edge Neural AI model. Raw audio is never sent.",
     "protocol": "I²S (16 kHz, 1024-sample windows)", "bus": "mic_i2s", "address": None,
     "signals": [("SCK/BCLK", "MIC_BCLK", "out", "i2s"), ("WS", "MIC_WS", "out", "i2s"), ("SD/DIN", "MIC_DIN", "in", "i2s")],
     "detection": "I²S signal validation: the firmware accepts a window only when enough samples arrive and they are not all zero (an unwired or dead data line reads as all zero or no data). A constant non-zero level is not rejected. There is no register to read.",
     "driver": "firmware/src/sensors/inmp441_mic.cpp", "measures": [("microphone", "Acoustic level (uncalibrated dBFS)", "dBFS")],
     "calibration": {"kind": "mic", "label": "Digital signal validation and noise baseline (relative dBFS, never dB SPL)", "where": "no firmware change; calibrated SPL needs an acoustic reference"},
     "health_index": 4, "status_keys": ["microphone"], "output_only": False,
     "electrical": "Source: 3.3 V device. GPIO 46 (SD) is a boot-strapping pin; documented as safe because the INMP441 tri-states while idle."},
    {"id": "rc522", "name": "RC522 RFID reader", "short": "RC522", "kind": "peripheral", "group": "Peripherals",
     "detail": "13.56 MHz reader. A registered card presented to it issues START or STOP through the same authenticated command path as the web page.",
     "protocol": "SPI", "bus": "rfid_spi", "address": None,
     "signals": [("SDA/SS", "RFID_SS", "out", "spi"), ("SCK", "RFID_SCK", "out", "spi"), ("MOSI", "RFID_MOSI", "out", "spi"), ("MISO", "RFID_MISO", "in", "spi"), ("RST", "RFID_RST", "out", "spi")],
     "detection": "SPI communication with a read of the chip VersionReg (0x37). The firmware reports pass or fail; the register value itself is not sent to the backend.",
     "driver": "firmware/src/sensors/rc522_driver.cpp", "measures": [],
     "calibration": {"kind": "functional", "label": "Functional reader check (not a numerical calibration)", "where": "no calibration"},
     "health_source": "rfid", "output_only": False,
     "electrical": "Source: GPIO 3 (MOSI) is the JTAG-source strapping pin; documented as safe with default eFuses."},
    {"id": "sh1106", "name": "SH1106 OLED display", "short": "SH1106", "kind": "peripheral", "group": "Peripherals",
     "detail": "128×64 monochrome status display on a software I²C bus. Annunciation only; it never feeds a decision.",
     "protocol": "I²C (software bit-banged)", "bus": "oled_i2c_sw", "address": None, "address_note": "library default (U8g2); not set in the source",
     "signals": [("SDA", "OLED_SDA", "bidir", "i2c"), ("SCL", "OLED_SCL", "out", "i2c")],
     "detection": "Output only. The firmware does not report display health, so its presence cannot be confirmed from software.",
     "driver": "U8g2 (SH1106_128X64_NONAME_F_SW_I2C)", "measures": [], "calibration": None, "output_only": True},
    {"id": "leds", "name": "Sensor-health LEDs (5)", "short": "LEDs", "kind": "indicator", "group": "Peripherals",
     "detail": "One LED per sensor: Hall, temperature, accelerometer, INA219, microphone. They mirror the firmware's sensor-health states.",
     "protocol": "GPIO output", "bus": None, "address": None,
     "signals": [("LED1 Hall", "LED_MOTOR", "out", "gpio_out"), ("LED2 Temp", "LED_TEMP", "out", "gpio_out"), ("LED3 Accel", "LED_ACCEL", "out", "gpio_out"),
                 ("LED4 INA219", "LED_INA", "out", "gpio_out"), ("LED5 Mic", "LED_MIC", "out", "gpio_out")],
     "detection": "Output only. The firmware reads nothing back, so whether an LED is fitted or lit cannot be confirmed from software.",
     "driver": "firmware/src/main.cpp (drive_health_led)", "measures": [], "calibration": None, "output_only": True},
    {"id": "buzzer", "name": "Buzzer", "short": "Buzzer", "kind": "indicator", "group": "Peripherals",
     "detail": "Sounds for 2 s on a new sensor fault and for a latched protective trip. Cosmetic settings can never silence a protective trip.",
     "protocol": "GPIO output", "bus": None, "address": None, "signals": [("+", "BUZZER", "out", "gpio_out")],
     "detection": "Output only. Nothing is read back.", "driver": "firmware/src/main.cpp", "measures": [], "calibration": None, "output_only": True},
]
_BY_ID = {c["id"]: c for c in CATALOG}

# Hardware names the firmware defines as UNCONFIGURED on purpose: they are not fitted and are not shown as components.
NOT_FITTED = ("ESTOP_INPUT", "MOTOR_RELAY", "LOCAL_RESET_BUTTON", "RGB_PIN")

BOARD = {
    "module": "ESP32-S3 N16R8", "flash": "16 MB", "psram": "8 MB octal", "pio_board": "esp32-s3-devkitc-1",
    "development_board": {"status": "NOT_VERIFIED", "text": "The development board carrying the module is not confirmed. The CH343 chip only identifies the USB-serial bridge, not the board, so its header order is not drawn as fact."},
}

# Who may reserve a pin and why (module facts from pinmap.h's own comment, mirrored as text; the NUMBERS come from the parsed predicates).
RESERVED_REASONS = [
    ("0, 45", "Boot / flash-voltage strapping"), ("19, 20", "Native USB D− / D+"), ("26–32", "SPI flash"), ("33–37", "Octal PSRAM (N16R8)"),
    ("43, 44", "UART0 TX / RX (serial bridge)"), ("15", "Intentionally unused by the v12 contract"), ("22–25", "Do not exist on the ESP32-S3 (datasheet GPIO list is 0–21 and 26–48)"),
]


# --------------------------------------------------------------------------------------------------------------------------------------------------
# 2b. Documented wiring (a second source, never the firmware): power, ground, passive parts and the motor-power path as the project docs write them down
# --------------------------------------------------------------------------------------------------------------------------------------------------
# The firmware records no power or ground connection; GPIO signal connections come only from pinmap.h (section 1). What follows is the INTENDED wiring as
# written in docs/architecture/PROJECT_OVERVIEW.md section 2 and docs/hardware/TORQVA_WIRING.md. Every entry carries the doc path, the section heading and a
# verbatim quote (backend/tests/test_torqva_hardware_wiring_docs.py checks each quote against the doc). Nothing here is verified on the rig. Where the docs
# are silent or contradict each other, nothing is connected and the gap is listed under ``unknowns``. No GPIO number appears here (signals stay pinmap-only).
# Terminal names use U+2212 for minus ("VIN−", "−"); the quotes keep the docs' own bytes (the INA219 table writes "VIN-" with an ASCII hyphen).
_OVERVIEW = "docs/architecture/PROJECT_OVERVIEW.md"
_EARLY_WIRING = "docs/hardware/TORQVA_WIRING.md"
_S_INA = "INA219 — Power Monitor"
_S_ADXL = "ADXL345 — Accelerometer"
_S_DS = "DS18B20 — Temperature"
_S_HALL = "A3144 Hall Sensor — Speed"
_S_BTS = "BTS7960 Motor Driver"
_S_I2C = "I²C Bus Architecture"
_S_PWR = "Power Architecture"
_S_GPIO = "Authoritative GPIO Map (`pinmap.h`)"


def _doc(section: str, quote: str, path: str = _OVERVIEW) -> Dict[str, str]:
    return {"path": path, "section": section, "quote": quote}


_WIRING: Dict[str, Any] = {
    "status": "documented_not_verified",
    "text": ("Power, ground, passive parts and the motor-power path as the project documentation writes them down: documented intent, NOT VERIFIED on the rig. "
             "The firmware records no power or ground connection; GPIO signal connections come only from the firmware pin table."),
    "sources": [_OVERVIEW, _EARLY_WIRING],
    "nets": [
        {"id": "v3v3", "label": "3.3 V logic", "kind": "power", "voltage": "3.3 V",
         "origin": {"component": "esp32", "terminal": "3V3", "source": _doc(_S_PWR, "ESP32-S3 USB 3.3V reg")},
         "members": [
             {"component": "ina219", "terminal": "VCC", "source": _doc(_S_INA, "| `VCC` | 3.3 V logic supply |")},
             {"component": "adxl345", "terminal": "VCC", "source": _doc(_S_ADXL, "| `VCC` | 3.3 V |")},
             {"component": "adxl345", "terminal": "CS", "source": _doc(_S_ADXL, "| `CS` | Tied HIGH (selects I²C mode) |"),
              "note": "The doc says tied HIGH; HIGH is taken as the module's own 3.3 V supply (an inference, the rail is not named)."},
             {"component": "ds18b20", "terminal": "VCC", "source": _doc(_S_DS, "| `VCC` | 3.3 V |")},
         ],
         "source": _doc(_S_PWR, "ESP32-S3 USB 3.3V reg")},
        {"id": "gnd", "label": "Common ground", "kind": "ground", "voltage": "0 V",
         "origin": {"component": "esp32", "terminal": "GND", "source": _doc(_S_PWR, "ESP32 GND (star)")},
         "members": [
             {"component": "ina219", "terminal": "GND", "source": _doc(_S_INA, "| `GND` | Common ground |")},
             {"component": "adxl345", "terminal": "GND", "source": _doc(_S_ADXL, "| `GND` | Common ground |")},
             {"component": "adxl345", "terminal": "SDO", "source": _doc(_S_ADXL, "| `SDO / ALT` | Tied to GND → address `0x53` |")},
             {"component": "ds18b20", "terminal": "GND", "source": _doc(_S_DS, "| `GND` | Common ground |")},
             {"component": "a3144", "terminal": "GND", "source": _doc(_S_HALL, "| `GND` Pin 2 | Common ground |")},
             {"component": "psu", "terminal": "−", "source": _doc(_S_PWR, "PSU GND ─────────────────── ESP32 GND (star)")},
             {"component": "motor", "terminal": "−", "source": _doc(_S_PWR, "Motor − terminal → PSU GND (common)")},
             {"component": "bts7960", "terminal": "B−", "source": _doc(_S_BTS, "Star-grounded to PSU negative; common with ESP32 GND"),
              "note": "The doc says the BTS7960 motor supply is star-grounded to the PSU negative; B− is the module's power-input ground terminal (a naming mapping)."},
         ],
         "source": _doc(_S_PWR, "PSU GND ─────────────────── ESP32 GND (star)")},
        {"id": "v24", "label": "24 V motor supply", "kind": "motor_power", "voltage": "24 V",
         "origin": {"component": "psu", "terminal": "+", "source": _doc(_S_PWR, "24 V DC bench PSU")},
         "members": [
             {"component": "ina219", "terminal": "VIN+", "source": _doc(_S_INA, "| `VIN+` | 24 V power supply")},
             {"component": "bts7960", "terminal": "B+", "source": _doc(_S_PWR, "BTS7960 motor supply (through bulk cap ≥470µF)"),
              "note": "The doc says 'motor supply' and 'power input'; B+ is the module's power-input terminal (a naming mapping)."},
         ],
         "source": _doc(_S_BTS, "| Motor supply | 24 V bus |")},
    ],
    "passives": [
        {"id": "r-ds18b20-pullup", "kind": "resistor", "value": "4.7 kΩ", "label": "DS18B20 DATA pull-up (4.7 kΩ to 3.3 V)",
         "ends": [{"component": "ds18b20", "terminal": "DQ", "pin_name": "TEMP_DATA"}, {"net": "v3v3"}], "placement": "breadboard",
         "source": _doc(_S_DS, "4.7 kΩ pull-up to 3.3 V"), "requirement": "documented"},
        {"id": "r-bts7960-ren-pulldown", "kind": "resistor", "value": "10 kΩ", "label": "BTS7960 R_EN pull-down (10 kΩ to GND, safe default-off)",
         "ends": [{"component": "bts7960", "terminal": "R_EN", "pin_name": "R_EN"}, {"net": "gnd"}], "placement": "driver",
         "source": _doc(_S_BTS, "pull-down 10 kΩ to GND for safe default-off"), "requirement": "documented"},
        {"id": "rc-a3144-filter", "kind": "rc", "value": "1 kΩ + 1 nF", "label": "A3144 output RC filter (listed as W1 in the docs)",
         "ends": [{"component": "a3144", "terminal": "OUT", "pin_name": "HALL_INPUT"}], "placement": "breadboard",
         "note": "The doc gives the values and says 'on output line'; the topology (where the resistor and the capacitor's other end connect) is not documented.",
         "source": _doc(_S_HALL, "1 kΩ + 1 nF on output line to suppress EMI"), "requirement": "documented"},
        {"id": "c-bts7960-bulk", "kind": "capacitor", "value": "≥ 470 µF / 35 V", "label": "BTS7960 bulk capacitor (≥ 470 µF / 35 V at the power input)",
         "ends": [{"component": "bts7960", "terminal": "B+"}], "placement": "motor_power",
         "note": "The doc places it at the BTS7960 power input; its second (negative) connection is not written down.",
         "source": _doc(_S_BTS, "| Bulk capacitor | ≥ 470 µF / 35 V | At BTS7960 power input"), "requirement": "documented"},
        {"id": "c-ina219-decoupling", "kind": "capacitor", "value": "100 nF", "label": "INA219 decoupling capacitor (100 nF)",
         "ends": [{"component": "ina219", "terminal": "VCC"}, {"component": "ina219", "terminal": "GND"}], "placement": "breadboard",
         "note": "Stated in the I²C section as 'each sensor'; its placement on the module or the breadboard is not documented.",
         "source": _doc(_S_I2C, "Each sensor has 100 nF decoupling cap."), "requirement": "documented"},
        {"id": "c-adxl345-decoupling", "kind": "capacitor", "value": "100 nF", "label": "ADXL345 decoupling capacitor (100 nF)",
         "ends": [{"component": "adxl345", "terminal": "VCC"}, {"component": "adxl345", "terminal": "GND"}], "placement": "breadboard",
         "note": "Stated in the I²C section as 'each sensor'; its placement on the module or the breadboard is not documented.",
         "source": _doc(_S_I2C, "Each sensor has 100 nF decoupling cap."), "requirement": "documented"},
    ],
    "motor_power": {
        "members": ["psu", "ina219", "bts7960", "motor"],
        "cables": [
            {"id": "cab-psu-ina219", "from": {"component": "psu", "terminal": "+"}, "to": {"component": "ina219", "terminal": "VIN+"}, "net": "v24",
             "source": _doc(_S_INA, "| `VIN+` | 24 V power supply")},
            {"id": "cab-ina219-motor", "from": {"component": "ina219", "terminal": "VIN−"}, "to": {"component": "motor", "terminal": "+"}, "net": None,
             "source": _doc(_S_PWR, "INA219 VIN- → Motor + terminal")},
            {"id": "cab-motor-psu", "from": {"component": "motor", "terminal": "−"}, "to": {"component": "psu", "terminal": "−"}, "net": "gnd",
             "source": _doc(_S_PWR, "Motor − terminal → PSU GND (common)")},
            {"id": "cab-psu-bts7960", "from": {"component": "psu", "terminal": "+"}, "to": {"component": "bts7960", "terminal": "B+"}, "net": "v24",
             "source": _doc(_S_PWR, "BTS7960 motor supply (through bulk cap ≥470µF)")},
            {"id": "cab-bts7960-psu", "from": {"component": "bts7960", "terminal": "B−"}, "to": {"component": "psu", "terminal": "−"}, "net": "gnd",
             "source": _doc(_S_BTS, "Star-grounded to PSU negative")},
            {"id": "cab-psu-esp32-gnd", "from": {"component": "psu", "terminal": "−"}, "to": {"component": "esp32", "terminal": "GND"}, "net": "gnd",
             "source": _doc(_S_PWR, "PSU GND ─────────────────── ESP32 GND (star)")},
        ],
        "note": ("The docs list INA219 VIN− → motor + (and motor − → PSU GND) and, separately, the BTS7960 motor supply from the 24 V bus; they do not say how "
                 "the BTS7960 outputs reach the motor or in which order the INA219 shunt and the BTS7960 sit in the 24 V path. Which order the rig uses is NOT VERIFIED."),
    },
    "unknowns": [
        {"component": "a3144", "terminal": "VCC",
         "text": ("Needs 4.5–24 V (A3144 datasheet); 3.3 V is below the minimum. The rail the rig uses is NOT VERIFIED (the Power Architecture's "
                  "'Sensor 3.3V rail (all)' does not settle it), so the pin is drawn unconnected. No decoupling capacitor is drawn for it either."),
         "source": _doc(_S_HALL, "The rail the rig uses is NOT VERIFIED")},
        {"component": "bts7960", "terminal": "M+",
         "text": "No doc gives the connection from the BTS7960 outputs to the motor; the docs instead list INA219 VIN− → motor +. Not drawn.",
         "source": _doc(_S_PWR, "INA219 VIN- → Motor + terminal")},
        {"component": "bts7960", "terminal": "M−",
         "text": "No doc gives the connection from the BTS7960 outputs to the motor; the docs instead list motor − → PSU GND. Not drawn.",
         "source": _doc(_S_PWR, "Motor − terminal → PSU GND (common)")},
        {"component": "ina219", "terminal": None,
         "text": "The order of the INA219 shunt and the BTS7960 in the 24 V path is NOT VERIFIED: the docs show VIN− going straight to the motor and the driver on its own branch.",
         "source": _doc(_S_INA, "Motor positive terminal (high-side, in-line)")},
        {"component": "ds18b20", "terminal": None,
         "text": "The I²C section says each sensor has a 100 nF decoupling capacitor; whether that covers the 1-Wire DS18B20 is not stated, so none is drawn for it.",
         "source": _doc(_S_I2C, "Each sensor has 100 nF decoupling cap.")},
        {"component": "inmp441", "terminal": None,
         "text": "Supply and ground wiring are not documented. The registry catalog describes it as a 3.3 V device, but no doc names the rail that feeds it.",
         "source": _doc(_S_GPIO, "INMP441 microphone")},
        {"component": "rc522", "terminal": None, "text": "Supply and ground wiring are not documented; the docs give only its SPI signals.",
         "source": _doc(_S_GPIO, "RC522 RFID reader")},
        {"component": "sh1106", "terminal": None, "text": "Supply and ground wiring are not documented; the docs give only its software I²C signals.",
         "source": _doc(_S_I2C, "SH1106 OLED (software I²C, separate)")},
        {"component": "leds", "terminal": None, "text": "The LEDs' series resistors and ground return are not documented; the docs give only their GPIO outputs.",
         "source": _doc(_S_GPIO, "Motor status LED")},
        {"component": "buzzer", "terminal": None, "text": "The buzzer's supply, driver and ground return are not documented; the docs give only its GPIO output.",
         "source": _doc(_S_GPIO, "Audible fault beep")},
    ],
    "breadboard": {"documented": False,
                   "text": ("Breadboard for bench tests only; final build soldered (TORQVA_WIRING.md, an early wiring plan the repository labels a historical draft). "
                            "Breadboard positions, hole numbers, rail assignment and jumper routes are illustrative."),
                   "source": _doc("3. Power & wiring rules", "**Breadboard for bench tests only**; final build soldered.", _EARLY_WIRING)},
    "components_extra": [
        {"id": "psu", "name": "24 V DC bench power supply", "short": "24 V PSU", "kind": "supply", "group": "Motor power",
         "detail": "The motor supply. Documented in the Power Architecture; the firmware cannot detect it, so it is not an inventory component.",
         "source": _doc(_S_PWR, "24 V DC bench PSU")},
    ],
}


def documented_wiring() -> Dict[str, Any]:
    """The documented (not verified) power, ground, passive and motor-power wiring. A fresh copy each call, so a caller may annotate it freely."""
    return copy.deepcopy(_WIRING)


def reserved_reason(g: int) -> Optional[str]:
    if g in (0, 45):
        return "boot / flash-voltage strapping"
    if g in (19, 20):
        return "native USB D−/D+"
    if 26 <= g <= 32:
        return "SPI flash"
    if 33 <= g <= 37:
        return "octal PSRAM (N16R8)"
    if g in (43, 44):
        return "UART0 TX/RX (serial bridge)"
    if g == 15:
        return "intentionally unused (v12 contract)"
    if g < 0 or g > 48:
        return "outside the ESP32-S3 GPIO range"
    if 22 <= g <= 25:
        return "not present on the ESP32-S3 (GPIO 22-25 do not exist)"
    return None


def _addr(comp: Dict[str, Any], facts: Dict[str, Any]) -> Optional[str]:
    if comp.get("address_key"):
        return facts.get(comp["address_key"])
    return None


def pin_table() -> Dict[str, Any]:
    """Every catalog signal with its GPIO from the source, plus the analysis (reserved, strapping, duplicates, shared buses, unassigned), plus ``wiring``: the
    documented power, ground, passive and motor-power wiring (a second source, documented intent, not verified; see ``documented_wiring``)."""
    src = pin_source()
    facts = firmware_source_facts()
    rows: List[Dict[str, Any]] = []
    for comp in CATALOG:
        for label, pname, direction, cls in comp.get("signals", []):
            entry = src["by_name"].get(pname) if src["available"] else None
            gpio = entry["gpio"] if entry else UNCONFIGURED
            rows.append({"component": comp["id"], "component_name": comp["name"], "signal": label, "pin_name": pname, "gpio": gpio if entry else None,
                         "direction": direction, "class": cls, "protocol": comp["protocol"], "bus": comp.get("bus"),
                         "address": _addr(comp, facts) or comp.get("address_note"), "group": entry["group"] if entry else None,
                         "required": bool(entry and entry["required"]), "source": src["path"] if entry else None,
                         "electrical": comp.get("electrical"),
                         "availability": "unknown" if not entry else ("unassigned" if gpio == UNCONFIGURED else "assigned"), "findings": []})
    findings: List[Dict[str, Any]] = []
    by_gpio: Dict[int, List[Dict[str, Any]]] = {}
    for r in rows:
        if r["gpio"] is not None and r["gpio"] != UNCONFIGURED:
            by_gpio.setdefault(r["gpio"], []).append(r)
    shared_roles = {"SDA", "SCL", "SCK", "MOSI", "MISO"}
    for g, rs in sorted(by_gpio.items()):
        if len(rs) > 1:
            same_bus = len({x["bus"] for x in rs}) == 1 and rs[0]["bus"] is not None and all(x["signal"] in shared_roles for x in rs)
            if same_bus:
                findings.append({"level": "info", "code": "SHARED_BUS", "gpio": g, "text": f"GPIO {g} is shared by design on bus {rs[0]['bus']} ({', '.join(x['component_name'] for x in rs)})."})
            else:
                f = {"level": "error", "code": "DUPLICATE_GPIO", "gpio": g, "text": f"GPIO {g} is assigned to more than one signal: " + "; ".join(f"{x['component_name']} {x['signal']}" for x in rs) + "."}
                findings.append(f)
                for x in rs:
                    x["findings"].append(f)
        for x in rs:
            why = reserved_reason(g)
            if why:
                f = {"level": "error", "code": "RESERVED_PIN", "gpio": g, "text": f"GPIO {g} is reserved on this module ({why}) but {x['component_name']} {x['signal']} uses it."}
                findings.append(f)
                x["findings"].append(f)
            if src["available"] and src["strap_spec"] and _in(g, src["strap_spec"]) and not why:
                cond = src.get("conditional_strap_spec") and _in(g, src["conditional_strap_spec"])
                f = {"level": "info" if cond else "warning", "code": "STRAPPING_PIN", "gpio": g,
                     "text": f"GPIO {g} is a boot-strapping pin; the source documents it as compatible with {x['component_name']} {x['signal']}." if cond else f"GPIO {g} is a boot-strapping pin."}
                findings.append(f)
                x["findings"].append(f)
    if src["available"]:
        for p in src["pins"]:
            if p["required"] and p["gpio"] == UNCONFIGURED:
                findings.append({"level": "error", "code": "REQUIRED_PIN_MISSING", "gpio": None, "text": f"{p['name']} is required by the firmware table but is not assigned."})
        names_in_catalog = {r["pin_name"] for r in rows}
        for p in src["pins"]:
            if p["name"] not in names_in_catalog and p["gpio"] != UNCONFIGURED and p["name"] not in NOT_FITTED:
                findings.append({"level": "warning", "code": "UNKNOWN_SOURCE_PIN", "gpio": p["gpio"], "text": f"{p['name']} (GPIO {p['gpio']}) is defined in the firmware table but no catalog component uses it."})
    else:
        findings.append({"level": "warning", "code": "SOURCE_MISSING", "gpio": None, "text": "The firmware pin table was not found on disk, so no GPIO number is shown. Nothing was invented."})
    if src["available"] and src["unavailable_spec"] and src["unavailable_spec"]["found"]:
        wider = [g for g in range(0, 49) if reserved_reason(g) and not _in(g, src["unavailable_spec"]) and g != src.get("unused_intentional")]
        if wider:
            findings.append({"level": "info", "code": "SOURCE_RULE_NARROWER", "gpio": None,
                             "text": "Firmware gpio_unavailable_on_n16r8() treats GPIO " + ", ".join(map(str, wider)) + " as assignable, but they do not exist on the ESP32-S3. No signal uses them; the registry never offers them as free."})
    assigned = set(by_gpio)
    free = []
    if src["available"]:
        for g in range(0, 49):
            if g not in assigned and not reserved_reason(g):
                free.append(g)
    gpios = []
    for g in range(0, 49):
        users = by_gpio.get(g, [])
        why = reserved_reason(g)
        strap = bool(src["available"] and src["strap_spec"] and _in(g, src["strap_spec"]))
        gpios.append({"gpio": g, "state": "reserved" if why else ("assigned" if users else ("free" if src["available"] else "unknown")), "reason": why, "strapping": strap,
                      "users": [f"{u['component']}:{u['signal']}" for u in users]})
    not_fitted = []
    if src["available"]:
        for n in NOT_FITTED:
            p = src["by_name"].get(n)
            if p is not None:
                not_fitted.append({"name": n, "gpio": p["gpio"], "note": "defined as UNCONFIGURED in the firmware: this hardware is not fitted and nothing is driven or read"})
    return {"source": {"path": src["path"], "available": src["available"]}, "rows": rows, "findings": findings, "free_gpios": free, "gpios": gpios,
            "not_fitted": not_fitted, "reserved_reasons": RESERVED_REASONS, "classes": SIGNAL_CLASSES, "board": BOARD,
            "errors": sum(1 for f in findings if f["level"] == "error"), "warnings": sum(1 for f in findings if f["level"] == "warning"),
            "wiring": documented_wiring()}


# --------------------------------------------------------------------------------------------------------------------------------------------------
# 3. Live evidence
# --------------------------------------------------------------------------------------------------------------------------------------------------
STATE_LABELS = {
    "signal_valid": "Signal valid", "responding": "Responding", "detected": "Detected", "awaiting_motion": "Awaiting motion", "awaiting_measurement": "Awaiting measurement",
    "invalid_readings": "Invalid readings", "unresponsive": "Unresponsive", "stale": "Stale", "unavailable": "No device data", "unidentified": "Unidentified",
    "configured": "Configured",
}
# Order for the worst-first roll-up.
SEVERITY = {"unresponsive": 5, "invalid_readings": 4, "unidentified": 4, "stale": 3, "awaiting_measurement": 2, "awaiting_motion": 1, "configured": 1, "unavailable": 2,
            "detected": 0, "responding": 0, "signal_valid": 0}


def _origin(snap: Dict[str, Any]) -> str:
    return str(snap.get("origin") or "none")


def _live(snap: Dict[str, Any]) -> bool:
    """A handshaken device whose telemetry is flowing. Everything else leaves component state as the last known evidence, marked stale."""
    return bool(snap.get("handshake")) and snap.get("connection") in ("CONNECTED",) and bool(snap.get("telemetry_fresh"))


def _led(snap: Dict[str, Any], i: Optional[int]) -> Optional[int]:
    leds = snap.get("sensor_health_leds")
    if i is None or not isinstance(leds, (list, tuple)) or i >= len(leds):
        return None
    return int(leds[i])


def _eval_sensor(comp: Dict[str, Any], snap: Dict[str, Any]) -> Tuple[str, str, List[str], str]:
    """(state, quality, evidence, identity) for one measuring component, from the firmware's own health state and the reading statuses."""
    ss = snap.get("sensor_status") or {}
    keys = comp.get("status_keys", [])
    statuses = [ss.get(k, "unavailable") for k in keys]
    led = _led(snap, comp.get("health_index"))
    drive_idle = str(snap.get("drive") or "IDLE").upper() == "IDLE"
    ev: List[str] = []
    if led is not None:
        ev.append("firmware health state: " + {0: "untested", 1: "OK", 2: "FAULT"}.get(led, str(led)))
    ev.append("readings: " + ", ".join(f"{k} {s}" for k, s in zip(keys, statuses)))
    ident = "responds only"
    if comp["id"] == "adxl345":
        ident = "identified by register (DEVID 0xE5 checked by the firmware before it starts the sensor)" if "valid" in statuses else "not identified (no valid stream)"
    elif comp["id"] == "ds18b20":
        ident = "1-Wire ROM id CRC-validated by the driver" if "valid" in statuses else "not identified (no valid reading)"
        if snap.get("ds18b20_warning"):
            ev.append(str(snap["ds18b20_warning"]))
            return "unidentified", "invalid", ev, "ROM id differs from the configured sensor"
    elif comp["id"] == "ina219":
        ident = "responds; the INA219 has no model-identification register"
    elif comp["id"] == "inmp441":
        ident = "I²S stream validated; no register to read"
    elif comp["id"] == "a3144":
        ident = "pulse signal only; no identity"
    if comp["id"] == "a3144" and "valid" in statuses:
        return "signal_valid", "valid", ev, ident
    # Conflicting or degraded evidence is never rounded up to "valid": one invalid reading, or the firmware's own FAULT state, outranks a valid reading beside it.
    if "invalid" in statuses or led == 2:
        if comp["id"] == "a3144" and drive_idle:
            # The firmware reports the speed as VALID (0 rpm) while the line is quiet and the shaft is still; it flags it INVALID only when its noise qualifier sees edges a still shaft
            # cannot make. So an invalid speed at idle is a measurement problem, not "no pulses yet". It is "awaiting" only until the backend has seen the invalid readings last
            # (sensor_health: failed), the same threshold the Overview uses for its critical Hall warning; after that the two pages must say the same thing.
            hall = ((snap.get("sensor_health") or {}).get("sensors") or {}).get("hall") or {}
            if hall.get("state") != "failed":
                return "awaiting_motion", "unavailable", ev + ["the firmware has withheld the speed for a moment; not yet a sustained failure"], ident
            c = snap.get("ctl") or {}
            ev.append("the speed has been invalid for more than 1 s with the drive idle: the firmware's noise check sees edges a stationary shaft cannot make "
                      "(electrical noise, a floating or miswired signal, or a sensor supply problem). It never shows such a speed as a number.")
            if all(isinstance(c.get(k), (int, float)) for k in ("hall_acc", "hall_rej", "hall_rc")):
                ev.append(f"edge counters since the board started: {int(c['hall_acc'])} accepted pulses, {int(c['hall_rej'])} rejected edges, {int(c['hall_rc'])} sub-threshold glitch edges")
        word = "unresponsive" if led == 2 and "invalid" not in statuses else "invalid_readings"
        if "valid" in statuses:
            ev.append("another reading of this part is valid, but the part is degraded: " + ("firmware health FAULT" if led == 2 else "a reading is invalid"))
        return word, "invalid", ev, ident
    if "valid" in statuses:
        return ("responding" if comp["id"] in ("ina219", "inmp441") else "signal_valid"), "valid", ev, ident
    if "stale" in statuses:
        return "stale", "stale", ev, ident
    if comp["id"] == "a3144":
        return ("awaiting_motion" if drive_idle else "awaiting_measurement"), "unavailable", ev + ["no pulse seen yet; not a fault while the shaft is stopped"], ident
    return "awaiting_measurement", "unavailable", ev + ["the firmware has not reported this sensor yet"], ident


def _eval_rfid(snap: Dict[str, Any]) -> Tuple[str, str, List[str], str]:
    rf = (snap.get("rfid") or {}).get("health")
    hw = snap.get("hw_state")
    if hw is None and not rf:
        return "awaiting_measurement", "unavailable", ["the firmware has not sent a hardware frame yet"], "not identified"
    if rf == 1:
        return "detected", "valid", ["reader probe passed (SPI VersionReg read)"], "SPI probe passed; the version value is not reported to the backend"
    if rf == 2:
        return "unresponsive", "invalid", ["reader probe failed: no valid VersionReg answer. Check the SPI wiring and 3.3 V supply."], "not identified"
    return "awaiting_measurement", "unavailable", ["reader health not determined yet"], "not identified"


def evaluate_inventory(snap: Dict[str, Any], now: Optional[float] = None, memory: Optional[Dict[str, Any]] = None,
                       verification: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """One snapshot -> an inventory. ``memory`` is the watch's per-component record of the last good evidence (so a lost device leaves STALE, not removed);
    ``verification`` holds the operator's physical-inspection attestations. Pure: no I/O, no hardware access."""
    now = time.time() if now is None else now
    memory = memory or {}
    verification = verification or {}
    table = pin_table()
    facts = firmware_source_facts()
    live = _live(snap)
    handshake = bool(snap.get("handshake"))
    origin = _origin(snap)
    simulated = origin == "device_firmware_simulation"
    rows_by_comp: Dict[str, List[Dict[str, Any]]] = {}
    for r in table["rows"]:
        rows_by_comp.setdefault(r["component"], []).append(r)
    ss = snap.get("sensor_status") or {}
    items: List[Dict[str, Any]] = []
    for comp in CATALOG:
        cid = comp["id"]
        mem = memory.get(cid) or {}
        evidence: List[str] = []
        identity = "not determinable from software"
        quality = "unavailable"
        if cid == "esp32":
            if live:
                state = "responding"
                evidence = [f"status frames arriving (device {snap.get('device_id') or '?'}, firmware {snap.get('firmware') or '?'})"]
                identity = {"verified": "identity proven with the per-device key", "mismatch": "device id does not match the expected id"}.get(str(snap.get("identity")), "device id claimed in the status frame (not yet proven)")
                quality = "valid"
            elif handshake:
                state, quality = "stale", "stale"
                evidence = ["the device has been heard from but telemetry is no longer fresh"]
            else:
                state = "stale" if mem.get("last_good") else "unavailable"
                evidence = ["no device is connected" + (" (last heard from " + time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(mem["last_good"])) + ")" if mem.get("last_good") else "")]
        elif comp.get("output_only"):
            state = "configured"
            quality = "unavailable"
            evidence = ["output only: " + comp["detection"]]
            if cid in ("leds", "buzzer"):
                leds = snap.get("sensor_health_leds")
                if leds is not None and live:
                    evidence.append("the firmware drives the LEDs from its sensor-health states; it cannot see whether they are fitted")
            if cid == "motor":
                cur = snap.get("values", {}).get("current") if live else None
                if cur and cur.get("valid") and not str(snap.get("drive") or "IDLE").upper() == "IDLE":
                    evidence.append("drive is active and current is measured")
        elif cid == "rc522":
            if live:
                state, quality, evidence, identity = _eval_rfid(snap)
            else:
                state, quality = ("stale" if mem.get("last_good") else "unavailable"), "stale" if mem.get("last_good") else "unavailable"
                evidence = ["no live device data"]
        else:
            if live:
                state, quality, evidence, identity = _eval_sensor(comp, snap)
            else:
                state, quality = ("stale", "stale") if mem.get("last_good") else ("unavailable", "unavailable")
                evidence = ["the device is not sending fresh telemetry" + ("; showing the last known evidence only" if mem.get("last_good") else "")]
        meas = []
        for key, label, unit in comp.get("measures", []):
            st = ss.get(key, "unavailable") if live else ("stale" if mem.get("last_good") else "unavailable")
            meas.append({"signal": key, "label": label, "unit": unit, "status": st,
                         "provenance": "SIMULATED" if simulated else ("MEASURED" if st == "valid" else ("STALE" if st == "stale" else "UNAVAILABLE"))})
        ver = verification.get(cid)
        pins = [{"signal": r["signal"], "pin_name": r["pin_name"], "gpio": r["gpio"], "direction": r["direction"], "class": r["class"]} for r in rows_by_comp.get(cid, [])]
        cal = comp.get("calibration")
        item = {
            "id": cid, "name": comp["name"], "short": comp["short"], "kind": comp["kind"], "group": comp["group"], "detail": comp["detail"], "protocol": comp["protocol"],
            "bus": comp.get("bus"), "address": _addr(comp, facts) or comp.get("address_note"), "pins": pins, "driver": comp["driver"],
            "detection_method": comp["detection"], "electrical": comp.get("electrical"),
            "state": state, "state_label": STATE_LABELS.get(state, state), "data_quality": quality, "evidence": evidence, "identity": identity,
            "output_only": bool(comp.get("output_only")), "measurements": meas,
            "provenance": "SIMULATED" if (simulated and live) else None,
            "last_response_unix": (now if (live and state in ("signal_valid", "responding", "detected")) else mem.get("last_good")),
            "calibration": ({"applicable": cal["kind"] != "functional", **cal} if cal else {"applicable": False, "kind": None, "label": "Not a measuring component", "where": None}),
            "firmware_compat": {"driver_in_firmware": True, "source": comp["driver"],
                                "note": "Present in the firmware source. Whether the RUNNING image contains it is not reported by the device."},
            "verification": {"status": "physically_verified" if ver else "verification_required", "by": (ver or {}).get("by"), "at": (ver or {}).get("at"), "note": (ver or {}).get("note"),
                             "wiring_id": (ver or {}).get("wiring_id")} if cid != "esp32" else {"status": "verification_required", "by": None, "at": None, "note": "Board model is not confirmed."},
        }
        items.append(item)
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for it in items:
        groups.setdefault(it["group"], []).append(it)
    counts: Dict[str, int] = {}
    for it in items:
        counts[it["state"]] = counts.get(it["state"], 0) + 1
    run_wiring = snap.get("wiring_id")
    sync = {
        "running_firmware": snap.get("firmware") if handshake else None, "source_firmware": facts.get("fw_version"),
        "running_wiring_id": run_wiring if handshake else None, "source_wiring_id": facts.get("wiring_id"),
        "firmware_matches_source": (None if not handshake or not facts.get("fw_version") else snap.get("firmware") == facts.get("fw_version")),
        "wiring_id_matches_source": (None if not handshake or not facts.get("wiring_id") else run_wiring == facts.get("wiring_id")),
        "note": "The pin table is the firmware SOURCE. The device does not report its own pin table, so the running image's pins are NOT VERIFIED; a matching firmware version and wiring id is evidence, not proof.",
    }
    return {"device": {"device_id": snap.get("device_id") if handshake else None, "firmware": snap.get("firmware") if handshake else None, "origin": origin,
                       "connection": snap.get("connection"), "live": live, "simulated": simulated, "port": snap.get("port"),
                       "transport": (snap.get("transport") or {}).get("kind") if snap.get("transport") else ("usb" if snap.get("port") else None)},
            "items": items, "groups": [{"name": n, "items": v} for n, v in groups.items()], "counts": counts, "sync": sync,
            "discovery": {"mode": "evidence from the firmware's own reports",
                          "supported": ["ADXL345: DEVID register (identified)", "DS18B20: 1-Wire ROM CRC (identified)", "INA219: responds, model not identifiable", "INMP441: I²S signal validation",
                                        "RC522: SPI VersionReg probe", "A3144: pulse validation (needs motion)"],
                          "not_supported": ["Finding hardware that is not in the catalog: the firmware performs no bus scan, and TORQVA does not probe buses or energise outputs to look for parts.",
                                            "Output-only parts (BTS7960, SH1106, LEDs, buzzer): presence cannot be detected from software."],
                          "unidentified_text": "Unidentified hardware — configuration or driver required."},
            "board": BOARD, "generated_unix": now}


# --------------------------------------------------------------------------------------------------------------------------------------------------
# 3b. Two views of one evaluation: what never changes while the firmware source is the same, and what does
# --------------------------------------------------------------------------------------------------------------------------------------------------
STATIC_ITEM_FIELDS = ("id", "name", "short", "kind", "group", "detail", "protocol", "bus", "address", "pins", "driver", "detection_method", "electrical", "output_only",
                      "calibration", "firmware_compat")
DYNAMIC_ITEM_FIELDS = ("id", "state", "state_label", "data_quality", "evidence", "identity", "provenance", "last_response_unix", "verification")
_descriptor_cache: Dict[str, Any] = {"key": None, "value": None}


def descriptor() -> Dict[str, Any]:
    """The static part of the inventory: component descriptions, GPIO configuration, detection methods, calibration kinds, the board and the discovery statement.

    None of it depends on the device, only on the firmware source the registry parses, so it is identical for every snapshot. ``revision`` is a content hash: a client
    that holds the descriptor with that revision never needs it again until the revision changes (the HTTP route also answers 304 to a matching ETag)."""
    key = (id(pin_source()), id(firmware_source_facts()))
    if _descriptor_cache["key"] == key:
        return _descriptor_cache["value"]
    inv = evaluate_inventory({}, 0.0)
    items = []
    for it in inv["items"]:
        d = {k: it[k] for k in STATIC_ITEM_FIELDS}
        d["measures"] = [{"signal": m["signal"], "label": m["label"], "unit": m["unit"]} for m in it["measurements"]]
        items.append(d)
    body: Dict[str, Any] = {"items": items, "group_order": list(dict.fromkeys(i["group"] for i in items)), "board": inv["board"], "discovery": inv["discovery"],
                            "source": {"firmware": inv["sync"]["source_firmware"], "wiring_id": inv["sync"]["source_wiring_id"], "note": inv["sync"]["note"]}}
    body["revision"] = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()[:16]
    _descriptor_cache.update(key=key, value=body)
    return body


def states_view(inv: Dict[str, Any]) -> Dict[str, Any]:
    """The dynamic part of one evaluation: a state, its evidence and freshness per component, the counts and what the device reports about itself."""
    items = []
    for it in inv["items"]:
        d = {k: it[k] for k in DYNAMIC_ITEM_FIELDS}
        d["measurements"] = [{"signal": m["signal"], "status": m["status"], "provenance": m["provenance"]} for m in it["measurements"]]
        items.append(d)
    sync = {k: inv["sync"][k] for k in ("running_firmware", "running_wiring_id", "firmware_matches_source", "wiring_id_matches_source")}
    return {"device": inv["device"], "items": items, "counts": inv["counts"], "sync": sync, "generated_unix": inv["generated_unix"], "descriptor_revision": descriptor()["revision"]}


# --------------------------------------------------------------------------------------------------------------------------------------------------
# 4. Exports
# --------------------------------------------------------------------------------------------------------------------------------------------------
def export_pins(fmt: str, snap: Optional[Dict[str, Any]] = None) -> Tuple[str, str, str]:
    """(content, media_type, filename) of the pin assignment table. Every row says it is the firmware SOURCE and that wiring is not verified unless attested."""
    t = pin_table()
    head = ["component", "signal", "gpio", "direction", "protocol", "bus", "address", "availability", "findings", "configuration_source", "physical_wiring"]
    rows = [[r["component_name"], r["signal"], "" if r["gpio"] is None else r["gpio"], r["direction"], r["protocol"], r["bus"] or "", r["address"] or "", r["availability"],
             "; ".join(f["code"] for f in r["findings"]), r["source"] or "source not found", "NOT VERIFIED"] for r in t["rows"]]
    if fmt == "csv":
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\n")
        w.writerow(head)
        w.writerows(rows)
        return buf.getvalue(), "text/csv", "torqva_pin_assignments.csv"
    if fmt == "md":
        lines = ["# TORQVA pin assignments", "", "Configuration source: " + t["source"]["path"] + ". Physical wiring is NOT VERIFIED unless an operator has attested an inspection.", "",
                 "| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
        lines += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
        lines += ["", "## Findings", ""] + (["- [%s] %s" % (f["level"], f["text"]) for f in t["findings"]] or ["- none"])
        return "\n".join(lines) + "\n", "text/markdown", "torqva_pin_assignments.md"
    return json.dumps({"pins": t["rows"], "findings": t["findings"], "source": t["source"], "board": BOARD}, indent=2), "application/json", "torqva_pin_assignments.json"
