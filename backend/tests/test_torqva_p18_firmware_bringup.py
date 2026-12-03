"""Bring-up checks (no board is touched): the supported firmware's frames must pass the REAL backend validator, the legacy text must not, and the PlatformIO environments must be
what the bring-up procedure says. The frames come from the real C++ core (fitl); this is a protocol test, NOT a USB connection."""
import json
import re
import subprocess
from pathlib import Path

import pytest

import sys
sys.path.insert(0, str(Path(__file__).parent.parent))
from torqva.device.wire_protocol import FrameError, parse_frame
from torqva.telemetry.device_state import DeviceModel

ROOT = Path(__file__).resolve().parents[2]
FW = ROOT / "firmware"
EXE = FW / ".pio" / "build" / "fitl" / "program.exe"
INI = "\n".join(l for l in (FW / "platformio.ini").read_text().splitlines() if not l.lstrip().startswith(";"))


def env(name):
    m = re.search(r"\[env:%s\](.*?)(?:\n\[|\Z)" % name, INI, re.S)
    return m.group(1) if m else ""


@pytest.mark.skipif(not EXE.exists(), reason="fitl CLI not built (pio run -e fitl)")
def test_every_frame_the_firmware_emits_passes_the_real_backend_validator_and_the_handshake_fields_are_present():
    p = subprocess.Popen([str(EXE), "--strict"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)

    def io(line):
        p.stdin.write(line + "\n"); p.stdin.flush(); out = []
        while True:
            l = p.stdout.readline().strip()
            if l == "#":
                return out
            out.append(l)
    lines = []
    for _ in range(6):
        lines += io('{"tick":500}')
    p.stdin.close(); p.wait(timeout=3)
    kinds, model = set(), DeviceModel()
    for i, l in enumerate(lines):
        f = parse_frame(l)                                  # raises FrameError if the firmware ever emitted something the backend rejects
        kinds.add(f["t"])
        model.ingest(f, float(i), float(i))
    assert {"fast", "slow", "status"} <= kinds
    st = model.status
    assert st["proto"] == 1 and st["dev"] == "FITL-1" and st["blk"] == "TRANSPORT_NOT_SECURED" and st["mode"] in ("SIM", "HW")
    assert (st["state"] == "OK") == (st["fm"] == 0)                         # a latched fault (here HEARTBEAT_LOST: no heartbeat was sent in 3 s) is always visible in the mask
    assert model.counters["gaps"] == 0 and model.counters["duplicates"] == 0                 # one gapless shared sequence
    assert model.values["rpm"]["valid"] and model.values["housing"]["valid"]
    assert all(len(l) <= 287 for l in lines)                                                  # fits the firmware line buffer and the backend bound


@pytest.mark.parametrize("legacy", ["--- OVERALL CONDITION ---", "STATUS              : MOTOR OFF", "[MOTOR] BTS7960 Driver DEACTIVATED: MOTOR OFF", "BUZZER              : OFF", "[TCP RX] Command received: 'MOTOR_ON'"])
def test_legacy_sketch_text_is_never_valid_telemetry(legacy):
    with pytest.raises(FrameError):
        parse_frame(legacy)


def test_a_status_frame_from_an_older_or_different_protocol_is_refused():
    old = json.dumps({"t": "status", "seq": 1, "ts": 1, "fw": "2.0.0", "wiring": "W", "limits_v": 1, "state": "OK", "reason": "NONE", "mode": "HW", "drive": "IDLE", "ctl": 0, "hb_age": 0, "test": 0})
    with pytest.raises(FrameError) as e:
        parse_frame(old)
    assert e.value.code == "UNSUPPORTED_PROTOCOL"


def test_platformio_environments_match_the_bringup_procedure():
    usb, uart = env("esp32s3"), env("esp32s3_uart")
    assert "board = esp32-s3-devkitc-1" in usb and "ARDUINO_USB_CDC_ON_BOOT=1" in usb                  # serial on the NATIVE USB port
    assert "extends = env:esp32s3" in uart and "ARDUINO_USB_CDC_ON_BOOT=0" in uart and "ARDUINO_USB_CDC_ON_BOOT=1" not in uart   # serial on UART0 = the CH343 bridge port
    for e in (usb, uart):
        for forbidden in ("TORQVA_LIMITS_APPROVED", "TORQVA_ESTOP_INPUT_WIRED", "upload_", "-t upload"):
            assert forbidden not in e, forbidden
    assert re.findall(r"^\[env:(\w+)\]", INI, re.M) == ["native", "fitl", "edge_host", "esp32s3", "esp32s3_edge_ai", "esp32s3_wireless_edge_ai", "esp32s3_uart", "esp32s3_wireless", "esp32s3_uart_wireless", "esp32s3_uart_wireless_edge_ai", "esp32s3_ota_led_v100", "esp32s3_ota_led_v110", "esp32s3_ota_led_v111", "esp32s3_ota_led_v112"]
    edge_uart_wireless = env("esp32s3_uart_wireless_edge_ai")
    assert "extends = env:esp32s3_uart_wireless" in edge_uart_wireless
    assert "ARDUINO_USB_CDC_ON_BOOT=0" in edge_uart_wireless
    assert "TORQVA_WIFI_LINK=1" in edge_uart_wireless and "TORQVA_EDGE_AI=1" in edge_uart_wireless
    # OTA LED bench profiles: native USB like esp32s3, motor control never enabled, OLED off (GPIO 5 is the LED), no interlock relaxed, never an upload setting
    for name in ("esp32s3_ota_led_v100", "esp32s3_ota_led_v110", "esp32s3_ota_led_v111", "esp32s3_ota_led_v112"):
        b = env(name)
        assert "extends = env:esp32s3" in b and "ARDUINO_USB_CDC_ON_BOOT=1" in b and "TORQVA_OTA_LED_BENCH=1" in b and "TORQVA_OLED=0" in b and "TORQVA_BENCH_BLINK_MS=" in b, name
        for forbidden in ("TORQVA_CONTROL_ENABLED", "TORQVA_KEY", "TORQVA_LIMITS_APPROVED", "TORQVA_ESTOP_INPUT_WIRED", "upload_", "-t upload"):
            assert forbidden not in b, (name, forbidden)
    # the Wi-Fi device link exists only in a bench profile; production profiles never carry it
    for name in ("esp32s3", "esp32s3_uart"):
        assert "TORQVA_WIFI_LINK" not in env(name), name
    assert "TORQVA_WIFI_LINK=1" in env("esp32s3_ota_led_v111")
    # 1.1.2 = 1.1.1 plus the USB serial robustness fix (src/communication/usb_out.cpp): same flags apart from the version
    flags = lambda name: re.search(r"build_flags = (.*)", env(name)).group(1)
    assert flags("esp32s3_ota_led_v112") == flags("esp32s3_ota_led_v111").replace('TORQVA_FW_VERSION=\\"1.1.1\\"', 'TORQVA_FW_VERSION=\\"1.1.2\\"')


@pytest.mark.skipif(not (FW / ".pio" / "build" / "esp32s3_uart" / "firmware.elf").exists(), reason="esp32s3_uart not built")
def test_built_artifact_is_torqva_firmware_not_the_legacy_sketch():
    b = (FW / ".pio" / "build" / "esp32s3_uart" / "firmware.elf").read_bytes()
    assert b.count(b'"proto":%u') >= 1 and b"NO_SECURE_SESSION" in b and b"LIMITS_NOT_APPROVED" in b and (b"UNPROVISIONED" in b or b"RIG-1" in b)
    assert b"MOTOR_ON" not in b and b"smart_motor" not in b and b"BTS7960" not in b
