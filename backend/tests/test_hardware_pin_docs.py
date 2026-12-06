"""The GPIO numbers in the current hardware documents equal the firmware's pin map (firmware/lib/torqva_core/drivers/pinmap.h).

An earlier wiring table put the A3144 output on GPIO 5 and both I2C buses on GPIO 8/9 while the firmware reads the Hall on GPIO 9; wiring built from it cannot reach the Hall input.
Historical documents are exempt only because they say so in their first lines; a current document must match."""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PINMAP = (ROOT / "firmware/lib/torqva_core/drivers/pinmap.h").read_text(encoding="utf-8")
PINS = {n: int(v) for n, v in re.findall(r"constexpr int ([A-Z_0-9]+) = (-?\d+);", PINMAP)}
CURRENT = ("docs/architecture/PROJECT_OVERVIEW.md", "docs/hardware/hardware.md")


def _doc(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _row_gpio(line: str):
    m = re.search(r"`GPIO (\d+)`|\*\*(−?\d+)\*\*", line)
    return int((m.group(1) or m.group(2)).replace("−", "-")) if m else None


def test_the_pin_map_was_read():
    assert PINS["HALL_INPUT"] == 9 and PINS["RPWM"] == 38 and len(PINS) > 25


def test_every_named_pin_row_in_the_current_documents_equals_the_firmware_map():
    for rel in CURRENT:
        seen = {}
        for line in _doc(rel).splitlines():
            if not line.startswith("|"):
                continue
            for name in re.findall(r"`([A-Z][A-Z_0-9]+)`", line):
                if name in PINS and name not in ("UNCONFIGURED",):
                    gpio = _row_gpio(line)
                    if gpio is not None:
                        seen[name] = gpio
                        assert gpio == PINS[name], f"{rel}: {name} is GPIO {PINS[name]} in pinmap.h but the document says {gpio}"
        required = [n for n, g in PINS.items() if g >= 0 and n not in ("UNUSED_GPIO_INTENTIONAL",)]
        missing = [n for n in required if n not in seen]
        assert not missing, f"{rel} does not list: {missing}"


def test_the_wiring_guide_connects_the_sensors_to_the_pins_the_firmware_reads():
    t = _doc("docs/hardware/HARDWARE_WIRING.md")
    hall = re.search(r"\| \| `OUT` / Pin 3 \| `GPIO (\d+)`", t)
    assert hall and int(hall.group(1)) == PINS["HALL_INPUT"], "the A3144 output must be on the Hall input pin"
    for dev, sda, scl in (("ADXL345", "ADXL_SDA", "ADXL_SCL"), ("INA219", "INA_SDA", "INA_SCL")):
        block = t[t.index(f"**{dev}**"):]
        block = block[:block.index("**", block.index("`SCL`") + 5)] if "`SCL`" in block else block
        gpios = [int(x) for x in re.findall(r"`SDA` \| `GPIO (\d+)`|`SCL` \| `GPIO (\d+)`", block[:900]) for x in x if x]
        assert gpios[:2] == [PINS[sda], PINS[scl]], f"{dev}: the guide says {gpios[:2]}, pinmap.h says {PINS[sda]}/{PINS[scl]}"
    assert "Wire.begin(16, 17)" in t and "Wire.begin(8, 9)" not in t


def test_the_hall_supply_is_documented_as_the_datasheet_range_never_as_a_fixed_3v3():
    for rel in ("docs/hardware/HARDWARE_WIRING.md", "docs/hardware/hardware.md", "docs/architecture/PROJECT_OVERVIEW.md"):
        t = _doc(rel)
        assert "4.5 V to 24 V" in t or "4.5–24 V" in t, f"{rel} must state the A3144 supply range"
        assert re.search(r"3\.3 ?V is below", t), f"{rel} must say that 3.3 V is below the minimum"
        assert "NOT VERIFIED" in t


def test_no_current_document_says_a_latched_trip_needs_a_power_cycle_or_a_local_button():
    for rel in CURRENT + ("docs/architecture/TORQVA_ARCHITECTURE.md",):
        t = _doc(rel)
        assert "latched trip requires power cycle" not in t and "reset needs authorized command **and** local button" not in t, rel


def test_historical_wiring_documents_carry_a_historical_label():
    assert "HISTORICAL" in _doc("docs/hardware/TORQVA_WIRING.md").splitlines()[0]
    assert "historical phase log" in _doc("docs/hardware/TORQVA_HARDWARE_READINESS.md")[:600]
