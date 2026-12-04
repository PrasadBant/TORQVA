"""Static checks of the production firmware's pin configuration (the files the firmware actually compiles). Complements the native pin-map tests. No hardware involved."""
import re
from pathlib import Path

FW = Path(__file__).resolve().parents[2] / "firmware"
PINMAP = (FW / "lib" / "torqva_core" / "drivers" / "pinmap.h").read_text()
MAIN = (FW / "src" / "main.cpp").read_text()
CONF = (FW / "src" / "drivers" / "config_pins.h").read_text()

INTENDED = {"OLED_SCL": 5, "OLED_SDA": 4, "ADXL_SDA": 16, "ADXL_SCL": 17, "INA_SDA": 7, "INA_SCL": 8, "TEMP_DATA": 6, "HALL_INPUT": 9, "LED_MOTOR": 10, "LED_TEMP": 11,
            "LED_ACCEL": 12, "LED_INA": 13, "LED_MIC": 42, "BUZZER": 14, "R_EN": 18, "L_EN": 21, "RPWM": 38, "LPWM": 39,
            "RFID_SS": 1, "RFID_SCK": 2, "RFID_MOSI": 3, "RFID_MISO": 40, "RFID_RST": 41, "MIC_BCLK": 47, "MIC_WS": 48, "MIC_DIN": 46}


def constants():
    out = {}
    for m in re.finditer(r"constexpr int (\w+) = (-?\d+|UNCONFIGURED);", PINMAP):
        out[m.group(1)] = -1 if m.group(2) == "UNCONFIGURED" else int(m.group(2))
    return out


def test_production_pinmap_equals_the_intended_reference_and_has_no_duplicates():
    c = constants()
    for k, v in INTENDED.items():
        assert c[k] == v, k
    owned = [v for k, v in c.items() if v >= 0 and k != "UNCONFIGURED"]
    assert len(owned) == len(set(owned)), "duplicate GPIO ownership"


def test_undocumented_interfaces_are_unconfigured_not_invented():
    c = constants()
    for k in ("MOTOR_RELAY", "LOCAL_RESET_BUTTON", "ESTOP_INPUT", "RGB_PIN"):
        assert c[k] == -1, k
    assert c["UNUSED_GPIO_INTENTIONAL"] == 15                                   # v12 contract reserves GPIO 15 intentionally unused until wired to hardware


def test_main_cpp_uses_named_pins_only_and_no_other_file_defines_a_gpio():
    # Except for standard ESP32-S3 BOOT/strapping pin (GPIO 0), all pins must be named constants
    main_no_boot = re.sub(r"(pinMode|digitalRead)\(\s*0\b[^)]*\)", "", MAIN)
    for pat in (r"pinMode\(\s*\d", r"digitalWrite\(\s*\d", r"digitalRead\(\s*\d", r"digitalPinToInterrupt\(\s*\d", r"Wire1?\.begin\(\s*\d", r"OneWire \w+\(\s*\d", r"ledc\w+\(\s*\d{2}"):
        assert not re.search(pat, main_no_boot), pat
    assert "#define PIN_" not in CONF and "#define PIN_" not in MAIN
    for f in (FW / "lib" / "torqva_core").rglob("*"):
        if f.name != "pinmap.h" and f.suffix in (".h", ".cpp"):
            assert not re.search(r"\bGPIO\s*\d|constexpr int \w+ = \d+;", f.read_text()) or f.name in ("estop.h",), f.name


def test_adxl345_and_oled_use_only_their_documented_pins_and_the_ina219_bus_is_separate():
    assert "Wire.begin(torqva_pins::ADXL_SDA, torqva_pins::ADXL_SCL)" in MAIN and "Wire1.begin(torqva_pins::INA_SDA, torqva_pins::INA_SCL)" in MAIN
    assert "torqva_pins::OLED_SCL, torqva_pins::OLED_SDA" in MAIN
    outputs = MAIN[MAIN.index("static void outputs_off()"):MAIN.index("static bool pwm_begin()")]
    for pin in ("ADXL_SDA", "ADXL_SCL", "OLED_SDA", "OLED_SCL", "INA_SDA", "INA_SCL"):
        assert pin not in outputs, pin                                       # bus pins are never driven as plain outputs
    for driven in ("R_EN", "L_EN", "RPWM", "LPWM", "LED_MOTOR", "LED_ACCEL", "BUZZER"):
        assert f"out_low({driven})" in outputs, driven


def test_raw_acceleration_is_never_labelled_vibration_in_the_firmware():
    adxl = (FW / "lib" / "torqva_core" / "drivers" / "adxl345.h").read_text() + MAIN
    assert "NOT vibration RMS" in adxl or "not vibration RMS" in adxl
    assert "in.vib_valid = false" in MAIN                                   # vibration RMS stays unimplemented/invalid


def test_pwm_failure_keeps_the_driver_disabled_and_is_latched():
    assert "g_pwm_ok = pwm_begin();" in MAIN and "if (!g_pwm_ok || !o.driver_enable || !o.relay_on)" in MAIN
    policy = (FW / "lib" / "torqva_core" / "shared" / "device.h").read_text()                 # the policy is one function now, shared with the native tests
    assert "apply_build_policy(cfg, TORQVA_OTA_LED_BENCH);" in MAIN
    assert "c.direct_mode = !led_bench;" in policy and "c.relaxed_interlocks = !led_bench;" in policy


def test_wiring_id_stays_unverified_and_fits_the_protocol_bound():
    m = re.search(r'#define TORQVA_WIRING_ID\s+"([^"]+)"', CONF)
    assert m and "UNVERIFIED" in m.group(1) and len(m.group(1)) <= 32
