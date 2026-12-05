"""Deterministic, source-grounded answers about the rig itself: GPIO assignments, sensor capabilities, firmware information and the live link state.

No language model is involved. Every number comes from the same place the Hardware Manager reads it:
  * GPIO numbers: ``firmware/lib/torqva_core/drivers/pinmap.h``, parsed at call time by ``torqva.device.hardware_registry`` (never copied here, so it cannot drift);
  * sensor capabilities (what it measures, bus, address, units, detection limits): the registry's component catalog and the firmware constants it parses;
  * the firmware the SOURCE would build (``config_pins.h``) and the firmware the CONNECTED device reports (the diagnostics snapshot), kept apart and labelled;
  * link state: the diagnostics snapshot (never the simulator's values for the physical device).
An answer is given only when the question resolves to specific data. Anything else returns ``None`` and the existing evidence-and-documents path decides (it may abstain).
Each answer carries ``evidence``: the file and the exact source line (or catalog field) every statement came from. Nothing here reads a bus, opens a port or sends a command.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from torqva.device import hardware_registry as hr

PIN_PATH = "firmware/lib/torqva_core/drivers/pinmap.h"
REGISTRY_PATH = "backend/torqva/device/hardware_registry.py"
CONFIG_PATH = "firmware/src/drivers/config_pins.h"

_GENERIC = frozenset({"sensor", "sensors", "motor", "driver", "display", "reader", "controller", "module", "dc", "board", "unit", "part", "chip", "and", "the", "of", "a", "an", "s3", "voltage", "current"})
# Design vocabulary that the catalog names do not contain. Each entry is a word an engineer uses for that part; the weight says how strongly the word identifies it.
_EXTRA = {
    "a3144": {"hall": 3.0, "tachometer": 2.0, "pulses": 1.5, "rpm": 2.0, "speed": 2.0, "shaft": 1.5},
    "ina219": {"shunt": 2.0, "amps": 2.0, "ampere": 2.0, "amperes": 2.0, "power": 1.0},
    "ds18b20": {"thermometer": 2.5, "onewire": 2.5, "1wire": 2.5, "housing": 2.0, "temperature": 2.0},
    "adxl345": {"vibration": 2.5, "accelerometer": 3.0, "acceleration": 2.0, "accel": 2.0},
    "inmp441": {"mic": 3.0, "microphone": 3.0, "acoustic": 2.5, "audio": 2.5, "sound": 2.5, "i2s": 2.0},
    "rc522": {"rfid": 3.0, "card": 1.5, "nfc": 2.0},
    "sh1106": {"oled": 3.0, "display": 2.0, "screen": 2.0},
    "bts7960": {"driver": 2.5, "hbridge": 2.5, "bridge": 2.0, "h": 0.0},
    "esp32": {"esp32": 3.0, "mcu": 2.0, "n16r8": 2.5},
    "motor": {"rs775": 3.0, "rs": 0.0, "motor": 1.2},
    "leds": {"led": 3.0, "leds": 3.0},
    "buzzer": {"buzzer": 3.0, "beeper": 2.0},
}
_NOT_FITTED = {
    "ESTOP_INPUT": r"e-?stop|emergency[\s-]+stop",
    "MOTOR_RELAY": r"\brelay\b|contactor",
    "LOCAL_RESET_BUTTON": r"reset button|local reset",
    "RGB_PIN": r"\brgb\b|neopixel|ws2812",
}
_SIGNAL_WORDS = {"sda": {"sda"}, "scl": {"scl"}, "sck": {"sck"}, "clock": {"bclk", "scl", "sck"}, "bclk": {"bclk"}, "mosi": {"mosi"}, "miso": {"miso"}, "rst": {"rst"}, "reset": {"rst"},
                 "ss": {"ss"}, "cs": {"ss"}, "select": {"ss", "ws"}, "ws": {"ws"}, "din": {"din", "sd"}, "dq": {"dq"}, "data": {"din", "dq", "sd", "sda"}, "rpwm": {"rpwm"}, "lpwm": {"lpwm"},
                 "r_en": {"r_en"}, "l_en": {"l_en"}, "out": {"out"}}


def _norm(q: str) -> str:
    return re.sub(r"\s+", " ", (q or "").lower().replace("²", "2").replace("’", "'")).strip()


def _words(q: str) -> List[str]:
    return re.findall(r"[a-z0-9_]+", _norm(q))


def _line(text: str, pattern: str) -> Optional[str]:
    m = re.search(rf"^[^\n]*{pattern}[^\n]*$", text or "", re.M)
    return m.group(0).strip() if m else None


def _source_text(path: Any) -> str:
    return hr._read(path) or ""                                                       # the registry's own reader: UTF-8, missing file -> ""


def _ev(path: str, snippet: Optional[str], claim: str) -> Dict[str, Any]:
    return {"path": path, "snippet": snippet or "", "claim": claim}


# ---------------------------------------------------------------------------------------------------------------- component resolution

def _alias_weights() -> Dict[str, Dict[str, float]]:
    out: Dict[str, Dict[str, float]] = {}
    for c in hr.CATALOG:
        w: Dict[str, float] = {}
        for t in _words(f"{c['name']} {c['short']} {c['id']}"):
            w[t] = 3.0 if re.search(r"\d", t) else (0.5 if t in _GENERIC else 2.0)
        for key, label, _unit in c.get("measures", []):
            for t in _words(f"{label} {key.replace('_', ' ')}"):
                w.setdefault(t, 0.3 if t in _GENERIC else 1.5)
        for t, v in _EXTRA.get(c["id"], {}).items():
            w[t] = max(w.get(t, 0.0), v) if v else w.get(t, 0.0)
        out[c["id"]] = w
    return out


def resolve_component(question: str) -> Optional[Dict[str, Any]]:
    """The catalog component the question is about, or None when no component stands out (ties and weak matches are not guessed)."""
    q = set(_words(question))
    q |= {t[:-1] for t in q if len(t) > 3 and t.endswith("s")}                           # plural -> singular ("sensors", "leds", "pins")
    scores = []
    for cid, weights in _alias_weights().items():
        s = sum(v for t, v in weights.items() if t in q)
        if s > 0:
            scores.append((s, cid))
    scores.sort(reverse=True)
    if not scores or scores[0][0] < 2.0:
        return None
    if len(scores) > 1 and scores[0][0] - scores[1][0] < 1.0:
        return None
    return hr._BY_ID[scores[0][1]]


# ---------------------------------------------------------------------------------------------------------------- GPIO assignments

def _pin_rows() -> Tuple[Dict[str, Any], str]:
    table = hr.pin_table()
    return table, _source_text(hr.PINMAP)


def _gpio_text(row: Dict[str, Any]) -> str:
    return f"GPIO {row['gpio']}" if row.get("gpio") not in (None, hr.UNCONFIGURED) else "not assigned (UNCONFIGURED)"


def _select_rows(rows: List[Dict[str, Any]], q: str) -> List[Dict[str, Any]]:
    words = set(_words(q))
    led = re.search(r"\bled\s*#?\s*(\d)\b", _norm(q))
    if led:
        picked = [r for r in rows if r["signal"].lower().startswith(f"led{led.group(1)} ")]
        if picked:
            return picked
    want: set = set()
    for w in words:
        want |= _SIGNAL_WORDS.get(w, set())
    for w in re.findall(r"\b(chip select|word select)\b", _norm(q)):
        want |= {"ss"} if w == "chip select" else {"ws"}
    named = [r for r in rows if r["pin_name"].lower() in words or r["pin_name"].lower().replace("_", " ") in _norm(q)]
    if named:
        return named
    if want:
        picked = [r for r in rows if want & set(re.findall(r"[a-z_]+", r["signal"].lower())) or want & {r["pin_name"].lower()}]
        if picked:
            return picked
    return rows


def pin_answer(question: str) -> Optional[Dict[str, Any]]:
    table, src = _pin_rows()
    if not table["source"]["available"]:
        return {"topic": "pin", "text": "The firmware pin table (firmware/lib/torqva_core/drivers/pinmap.h) is not available here, so no GPIO number is stated.", "evidence": []}
    qn = _norm(question)
    # reverse: what is on GPIO n
    m = re.search(r"\b(?:gpio|pin|io)\s*#?\s*(\d{1,2})\b", qn)
    if m and not re.search(r"\b(led)\s*\d", qn):
        n = int(m.group(1))
        g = next((x for x in table["gpios"] if x["gpio"] == n), None)
        if g is None:
            return {"topic": "pin", "text": f"GPIO {n} does not exist on the ESP32-S3 (the GPIO range here is 0 to 48).", "evidence": [_ev(PIN_PATH, None, "range check")]}
        users = [r for r in table["rows"] if r["gpio"] == n]
        if users:
            parts = [f"{u['component_name']} {u['signal']} ({u['pin_name']})" for u in users]
            text = f"GPIO {n} is used by " + "; ".join(parts) + "." + (" It is a boot-strapping pin, which the firmware source documents as compatible with this use." if g["strapping"] else "")
            ev = [_ev(PIN_PATH, _line(src, rf"\b{u['pin_name']}\b\s*=\s*{n}\b"), f"{u['pin_name']} = {n}") for u in users]
            return {"topic": "pin", "text": text, "evidence": ev}
        if g["reason"]:
            return {"topic": "pin", "text": f"GPIO {n} is not assigned to any signal: it is reserved on this module ({g['reason']}).", "evidence": [_ev(PIN_PATH, _line(src, r"gpio_unavailable_on_n16r8"), "reserved pins")]}
        return {"topic": "pin", "text": f"GPIO {n} is not assigned to any signal in the firmware pin table; it is free.", "evidence": [_ev(PIN_PATH, None, "pin table")]}
    comp = resolve_component(question)
    if comp is None:
        m = re.search(r"\b(antenna|wi-?fi|bluetooth|usb|battery|power supply|ground|gnd|3\.3 ?v|5 ?v)\b", qn)
        if m:                                                                              # a signal that is not a GPIO function in the pin table: say so from the table, never guess a pin
            return {"topic": "pin", "text": f"No GPIO in the firmware pin table is assigned to the {m.group(1)}: the pin table has no signal for it, so there is no GPIO number to give. Source: {PIN_PATH}.", "evidence": [_ev(PIN_PATH, None, "no such signal in the pin table")]}
        return None
    rows = [r for r in table["rows"] if r["component"] == comp["id"]]
    if not rows:
        return {"topic": "pin", "text": f"{comp['name']} has no GPIO signal of its own (it is not wired to a pin in the firmware pin table).", "evidence": [_ev(REGISTRY_PATH, f"id: {comp['id']}", "no signals")]}
    sel = _select_rows(rows, question)
    bits, ev = [], []
    for r in sel:
        bits.append(f"{r['signal']} = {_gpio_text(r)} ({r['pin_name']})")
        ev.append(_ev(PIN_PATH, _line(src, rf"\b{r['pin_name']}\b\s*=\s*-?\d+|\b{r['pin_name']}\b\s*=\s*UNCONFIGURED"), f"{r['pin_name']} = {r['gpio']}"))
    return {"topic": "pin", "text": f"{comp['name']}: " + "; ".join(bits) + f". Source: {PIN_PATH}.", "evidence": ev}


def wrong_variant_answer(question: str) -> Optional[Dict[str, Any]]:
    """A question that assumes a different ESP32 variant than the one the rig is built around: corrected from the component catalog, not answered as if the premise were true."""
    m = re.search(r"\besp-?32[\s-]?(c[236]|s2|h2|p4|c61)\b|\besp8266\b|\besp32[\s-]?(?:wroom|wrover)\b", _norm(question))
    if not m:
        return None
    esp = hr._BY_ID.get("esp32")
    if not esp:
        return None
    return {"topic": "premise", "text": f"The question assumes a different chip than the rig uses. The catalog lists the controller as the {esp['name']} (not {m.group(0).upper()}). {esp['detail']}",
            "evidence": [_ev(REGISTRY_PATH, "id: esp32", f"controller is {esp['name']}")]}


def not_fitted_answer(question: str) -> Optional[Dict[str, Any]]:
    table, src = _pin_rows()
    qn = _norm(question)
    for name, rx in _NOT_FITTED.items():
        if re.search(rx, qn):
            entry = next((n for n in table["not_fitted"] if n["name"] == name), None)
            if entry is None:
                return None
            line = _line(src, rf"\b{name}\b\s*=\s*UNCONFIGURED")
            note = {"ESTOP_INPUT": " A hardware emergency-stop input is not part of this rig's pin table unless an external circuit is wired and declared; STOP is the authenticated STOP command and the firmware's own protections.",
                    "MOTOR_RELAY": " The motor supply is not switched by a firmware-controlled relay.", "LOCAL_RESET_BUTTON": "", "RGB_PIN": " The RGB LED is disabled because GPIO 48 is the microphone word-select line."}[name]
            return {"topic": "not_fitted", "text": f"{name} is UNCONFIGURED in the firmware pin table: this hardware is not fitted and no GPIO is assigned, read or driven for it.{note} Source: {PIN_PATH}.", "evidence": [_ev(PIN_PATH, line, f"{name} = UNCONFIGURED")]}
    return None


# ---------------------------------------------------------------------------------------------------------------- sensor capabilities

_ATTRS = (
    ("address", re.compile(r"\baddress\b")), ("rate", re.compile(r"sample rate|sampling rate|samples per second|\bkhz\b|\bhz\b")),
    ("unit", re.compile(r"\bunits?\b|\bin what\b|report\w* (?:its|the|a)? ?(?:level|value|reading)")), ("interface", re.compile(r"\b(?:interface|protocol|communicat\w*)\b|\b(?:which|what) (?:i2c )?bus\b|\b(?:i2c|spi|i2s|uart)\b")),
    ("range", re.compile(r"\b(?:maximum|max|range|rated?|absolute|limit)\b")), ("pulses", re.compile(r"pulses? per rev")), ("shunt", re.compile(r"\bshunt\b")),
    ("raw", re.compile(r"\braw audio\b|\bsend\w* (?:the )?audio\b")), ("measures", re.compile(r"\bmeasur\w*|\bdetect\w*|\bsens(?:e|es|ing)\b|\bused for\b|\bwhat does .{0,25} do\b|\breport\w*|\bwhat is .{0,25} for\b")),
    ("part", re.compile(r"\b(?:which|what) (?:\w+ )?(?:part|chip|module|component|model|sensor|driver)\b|\bwhat (?:part|chip|model|module)\b|\bwhat is the (?:motor )?driver\b")),
)


_LIMITS_TOPIC = re.compile(r"handl|exceed|\babove\b|\bbelow\b|happen|behav|\bwhen\b|\bwhy\b|trip|protection|threshold|time-?out|heartbeat|watchdog|over-?speed|over-?current|over-?temp|\btiers?\b|polic(?:y|ies)|partition|\bota\b|\btoken\b|\bduty\b|verified|extended|ramp", re.I)
_PLAIN_READ = re.compile(r"\s*(?:please\s+)?(?:report|give|tell|show|read|what(?:'s|s| is| are)|whats)\b")
_NAMES_A_DEVICE = re.compile(r"\bsensors?\b|\bprobe\b|\bmodule\b|\bchip\b|\bdrivers?\b|\ba3144\b|\bhall\b|\bds18b20\b|\bina219\b|\badxl\w*\b|\baccelerometer\b|\bmicrophone\b|\bmic\b|\boled\b|\bdisplay\b|\bbuzzer\b|\bleds?\b|\brfid\b|\breader\b|\bshunt\b|\bbts7960\b|\bthermometer\b|\bpart\b")
_UNDOCUMENTED = re.compile(r"\b(?:price|cost|supplier|vendor|seller|purchase|warranty|serial number|part number|lifespan|lifetime|delivery|stock)\b", re.I)


def _facts() -> Dict[str, Any]:
    return hr.firmware_source_facts()


def capability_answer(question: str) -> Optional[Dict[str, Any]]:
    qn = _norm(question)
    facts = _facts()
    if re.search(r"\bshunt\b", qn) and facts.get("shunt_ohm") is not None and not resolve_component(question):
        line = _line(_source_text(hr.CONFIG_PINS), r"TORQVA_SHUNT_OHM\s+[0-9.]+")
        return {"topic": "capability", "text": f"The current-sense shunt is {facts['shunt_ohm']:g} ohm (TORQVA_SHUNT_OHM in {CONFIG_PATH}).", "evidence": [_ev(CONFIG_PATH, line, "TORQVA_SHUNT_OHM")]}
    comp = resolve_component(question)
    if comp is None:
        return None
    if _LIMITS_TOPIC.search(qn) and not re.search(r"\baddress\b|\binterface\b|\bsample rate\b", qn):
        return None                                                                       # protection thresholds, trips, timeouts and OTA details live in the documents, not in the component catalog
    attrs = [a for a, rx in _ATTRS if rx.search(qn)]
    if _UNDOCUMENTED.search(qn):
        what = _UNDOCUMENTED.search(qn).group(0).lower()
        return {"topic": "not_recorded", "text": f"The project sources do not record the {what} of the {comp['name']}, so I can't answer this from them.", "evidence": [_ev(REGISTRY_PATH, f"id: {comp['id']}", "no such field in the catalog")]}
    if not attrs:
        return None                                                                       # the component is named but no recorded attribute is asked for: never answer with a generic description
    if attrs == ["measures"] and not _NAMES_A_DEVICE.search(qn):
        return None                                                                       # "report the shaft speed", "what is the motor speed": a request for the reading, which the live telemetry answers
    lines: List[str] = []
    ev: List[Dict[str, Any]] = [_ev(REGISTRY_PATH, f"id: {comp['id']}", f"catalog entry for {comp['name']}")]
    name = comp["name"]
    proto = comp.get("protocol") or ""
    if "address" in attrs:
        addr = hr._addr(comp, facts)
        if addr:
            src_line = _line(_source_text(hr.MAIN_CPP if comp["id"] == "ina219" else hr.ADXL_H), r"(?:TORQVA_INA219_ADDR|ADXL345_I2C_ADDR)\s*=?\s*0x[0-9A-Fa-f]+")
            lines.append(f"{name} I2C address: {addr}.")
            ev.append(_ev("firmware/src/main.cpp" if comp["id"] == "ina219" else "firmware/lib/torqva_core/drivers/adxl345.h", src_line, f"address {addr}"))
        else:
            lines.append(f"No I2C address for {name} is recorded in the firmware source" + (f" ({comp['address_note']})." if comp.get("address_note") else "."))
    if "rate" in attrs:
        m = re.search(r"(\d+(?:\.\d+)?)\s*kHz", proto)
        lines.append(f"{name} sample rate: {m.group(1)} kHz ({proto})." if m else f"No sample rate for {name} is recorded in the catalog.")
    if "unit" in attrs or "measures" in attrs:
        if comp.get("measures"):
            lines.append(f"{name} measures " + "; ".join(f"{label} ({unit})" for _k, label, unit in comp["measures"]) + ".")
        else:
            lines.append(f"{name} does not measure a process quantity" + ("; it is an output only." if comp.get("output_only") else "."))
    if "interface" in attrs:
        lines.append(f"{name} interface: {proto}.")
    if "range" in attrs and comp.get("electrical"):
        lines.append(comp["electrical"])
    if "pulses" in attrs and facts.get("hall_pulses_per_rev") is not None:
        lines.append(f"The firmware assumes {facts['hall_pulses_per_rev']:g} Hall pulse per shaft revolution (HALL_PULSES_PER_REV).")
        ev.append(_ev(CONFIG_PATH, _line(_source_text(hr.CONFIG_PINS), r"HALL_PULSES_PER_REV\s+[0-9.]+"), "HALL_PULSES_PER_REV"))
    if "shunt" in attrs and comp["id"] == "ina219" and facts.get("shunt_ohm") is not None:
        lines.append(f"The current-sense shunt is {facts['shunt_ohm']:g} ohm (TORQVA_SHUNT_OHM).")
        ev.append(_ev(CONFIG_PATH, _line(_source_text(hr.CONFIG_PINS), r"TORQVA_SHUNT_OHM\s+[0-9.]+"), "TORQVA_SHUNT_OHM"))
    if "part" in attrs:
        lines.append(f"This is the {name}.")
    lines.append(comp["detail"])
    return {"topic": "capability", "text": " ".join(lines), "evidence": ev}


def sensor_list_answer(question: str) -> Optional[Dict[str, Any]]:
    qn = _norm(question)
    if not re.search(r"\b(?:what|which|list|how many)\b.{0,30}\bsensors?\b|\bsensors?\b.{0,40}\b(?:fitted|installed|does the rig|on the rig|are there|have|has|available on|used)\b", qn):
        return None
    if resolve_component(question) is not None:
        return None
    sensors = [c for c in hr.CATALOG if c["kind"] == "sensor"]
    bits = [f"{c['name']} ({', '.join(label for _k, label, _u in c['measures'])})" for c in sensors]
    return {"topic": "sensor_list", "text": f"The rig has {len(sensors)} sensors: " + "; ".join(bits) + ". Other fitted parts: RC522 RFID reader, SH1106 OLED display, five sensor-health LEDs and a buzzer.",
            "evidence": [_ev(REGISTRY_PATH, f"id: {c['id']}", f"{c['name']} is a catalog sensor") for c in sensors]}


# ---------------------------------------------------------------------------------------------------------------- firmware information and live link state

def _snap(diag: Any) -> Dict[str, Any]:
    try:
        return diag.snapshot() or {}
    except Exception:                                                                    # noqa: BLE001 - a state question must never break the answer path
        return {}


def firmware_answer(question: str, mode: str, diag: Any) -> Optional[Dict[str, Any]]:
    qn = _norm(question)
    facts = _facts()
    cfg = _source_text(hr.CONFIG_PINS)
    if re.search(r"\bpwm\b.{0,20}\b(?:frequency|freq|hz)\b|\bpwm frequency\b|\bdrive frequency\b", qn) and facts.get("pwm_freq_hz"):
        return {"topic": "firmware", "text": f"The motor PWM frequency is {facts['pwm_freq_hz']} Hz ({facts['pwm_freq_hz'] // 1000} kHz), PWM_FREQ_HZ in {CONFIG_PATH}.", "evidence": [_ev(CONFIG_PATH, _line(cfg, r"PWM_FREQ_HZ\s+\d+"), "PWM_FREQ_HZ")]}
    if re.search(r"\bpwm\b.{0,20}\b(?:resolution|bits?)\b", qn) and facts.get("pwm_res_bits"):
        return {"topic": "firmware", "text": f"The motor PWM resolution is {facts['pwm_res_bits']} bits, PWM_RES_BITS in {CONFIG_PATH}.", "evidence": [_ev(CONFIG_PATH, _line(cfg, r"PWM_RES_BITS\s+\d+"), "PWM_RES_BITS")]}
    wants_version = re.search(r"\b(?:firmware|fw)\b.{0,40}\bversion\b|\bversion\b.{0,30}\b(?:firmware|fw)\b|\bwhich firmware\b|\bwhat firmware\b", qn)
    wants_wiring = re.search(r"\bwiring (?:id|identifier)\b", qn)
    wants_profile = re.search(r"\b(?:firmware )?profile\b", qn) and re.search(r"\b(?:firmware|device|board|running)\b", qn)
    wants_proto = re.search(r"\bprotocol version\b|\bwire protocol\b", qn)
    if not (wants_version or wants_wiring or wants_profile or wants_proto):
        return None
    live_q = re.search(r"\b(?:connected|device|board|running|currently|installed|reports?|on the rig|flashed)\b", qn) and not re.search(r"\b(?:source|next build|would contain|declare[sd]?|in the firmware source|source tree)\b", qn)
    ev: List[Dict[str, Any]] = []
    out: List[str] = []
    snap = _snap(diag) if mode.upper() == "PHYSICAL" else {}
    connected = bool(snap.get("handshake")) and str(snap.get("connection", "")).lower() not in ("", "disconnected", "none", "offline")
    if live_q or wants_profile or wants_proto:
        if mode.upper() == "SIMULATION":
            out.append("Simulation mode has no physical device, so there is no running firmware to report.")
        elif not connected:
            out.append("No device is connected, so the running firmware version, profile and protocol version are not known.")
        else:
            bits = [f"firmware {snap.get('firmware') or 'unknown'}", f"wiring id {snap.get('wiring_id') or 'unknown'}", f"wire protocol {snap.get('wire_protocol') if snap.get('wire_protocol') is not None else 'unknown'}"]
            if snap.get("firmware_mode"):
                bits.append(f"firmware mode {snap['firmware_mode']}")
            out.append("The connected device reports " + ", ".join(bits) + " (live device status).")
            ev.append(_ev("live device status", "", "diagnostics snapshot"))
    if not live_q:                                                                       # a question about the connected device is answered from the device, never from the source tree
        if facts.get("fw_version") and (wants_version or not live_q):
            out.append(f"The firmware source declares version {facts['fw_version']} ({CONFIG_PATH}); that is what the next build contains, not necessarily what is on a board." if wants_version else "")
            ev.append(_ev(CONFIG_PATH, _line(cfg, r"#define\s+TORQVA_FW_VERSION"), "TORQVA_FW_VERSION"))
        if facts.get("wiring_id") and wants_wiring:
            out.append(f"The firmware source declares wiring id {facts['wiring_id']} (TORQVA_WIRING_ID in {CONFIG_PATH}).")
            ev.append(_ev(CONFIG_PATH, _line(cfg, r"#define\s+TORQVA_WIRING_ID"), "TORQVA_WIRING_ID"))
    text = " ".join(s for s in out if s)
    return {"topic": "firmware", "text": text, "evidence": ev} if text else None


def state_answer(question: str, mode: str, diag: Any) -> Optional[Dict[str, Any]]:
    qn = _norm(question)
    asks_session = re.search(r"\b(?:secure|authenticated)?\s*session\b", qn) and re.search(r"\b(?:active|open|established|authenticated|exists?|valid)\b", qn)
    asks_id = re.search(r"\bdevice id\b|\b(?:which|what) (?:device|board)\b.{0,25}\bconnected\b|\bdevice (?:name|identity)\b", qn)
    asks_fresh = re.search(r"\btelemetry\b.{0,30}\b(?:fresh|stale|live|recent|old|age)\b|\b(?:is|are) .{0,20}\bfresh\b", qn)
    asks_conn = re.search(r"\b(?:connection|link) (?:state|status)\b|\bwhat is the (?:state of the )?connection\b", qn)
    asks_report = re.search(r"\b(?:reporting|sending|streaming|providing)\b.{0,30}\b(?:speed|rpm|current|voltage|temperature|data|telemetry|readings?|values?)\b", qn)
    if not (asks_session or asks_id or asks_fresh or asks_conn or asks_report):
        return None
    if mode.upper() == "SIMULATION":
        return {"topic": "state", "text": "Simulation mode: there is no physical device, so there is no device link, session or device id; the values are simulated.", "evidence": [_ev("live application state", "", "mode SIMULATION")]}
    snap = _snap(diag)
    conn = str(snap.get("connection", "DISCONNECTED"))
    connected = bool(snap.get("handshake")) and conn.lower() not in ("", "disconnected", "none", "offline")
    if not connected:
        what = ("a secure session" if asks_session else "a device id" if asks_id else "telemetry" if (asks_fresh or asks_report) else "a link")
        return {"topic": "state", "text": f"No device is connected (connection state {conn.lower()}), so there is no {what} to report.", "evidence": [_ev("live device status", "", f"connection {conn}")]}
    fresh = snap.get("telemetry_fresh")
    age = snap.get("telemetry_age_s")
    if asks_session:
        return {"topic": "state", "text": "Yes: the device is connected and the authenticated handshake is complete.", "evidence": [_ev("live device status", "", "handshake true")]}
    if asks_id:
        return {"topic": "state", "text": f"The connected device reports id {snap.get('device_id') or 'unknown'}.", "evidence": [_ev("live device status", "", "device_id")]}
    return {"topic": "state", "text": f"Connection state: {conn.lower()}; telemetry is {'fresh' if fresh else 'STALE'}" + (f", {age:.1f} s old" if isinstance(age, (int, float)) else "") + ".", "evidence": [_ev("live device status", "", "telemetry_fresh")]}


# ---------------------------------------------------------------------------------------------------------------- entry points

# A link-status or run-state question ("is the ESP32 connected", "is the motor running") belongs to the live-state path, whatever component it names.
_STATUS_Q = re.compile(r"\b(?:is|are)\s+(?:the\s+|a\s+)?(?:\w+\s+){0,2}(?:connected(?!\s+to)|online|offline|running|reachable|linked|spinning|stopped)\b|\bwhat (?:is|are) the (?:current|present) \w+", re.I)
_PIN_INTENT = re.compile(r"\b(?:gpio|gpios|pin|pins|pinout|wired|wiring|which io)\b|\bconnect\w*\s+to\b|\bconnect\w*\b.{0,15}\b(?:display|reader|sensor|microphone|driver)\b|\bwhat is connected\b|\bled\s*\d\b")
_FACT_TOPIC = re.compile(r"\b(?:gpio|pin|pins|pinout|wired|wiring id|firmware version|which firmware|what firmware|pwm (?:frequency|resolution)|i2c|i2s|spi|address|sensors?|measures?|interface|sample rate|unit|"
                         r"secure session|device id|fitted|e-?stop|emergency stop|relay|shunt|pulses per rev|protocol version|profile)\b", re.I)


def looks_like_fact_question(question: str) -> bool:
    """Cheap test the router uses to mark a question as being about the rig's own hardware, wiring, sensors or firmware."""
    return bool(_FACT_TOPIC.search(question or ""))


_IGNORED = frozenset({"drive", "drives", "driven", "control", "controls", "controlled", "attached", "assigned", "assign", "line", "lines", "belong", "carry", "carries", "unit", "report", "level", "measure", "measured", "rate", "range", "rating", "protocol", "bus", "i2c", "spi", "i2s", "uart", "sample", "sampling", "maximum", "max", "gpio", "gpios", "pin", "pins", "pinout", "io", "wired", "wiring", "connected", "connect", "signal", "signals", "address", "interface", "sensor", "sensors", "fitted", "installed", "rig"})


def _answers_the_question(question: str, result: Dict[str, Any]) -> bool:
    """A catalog or pin answer is returned only if it addresses what was asked: the question's own subject words (those that are not the component's name or a generic hardware word) must
    appear in the answer. 'What is the audio window length for Edge AI capture' names the microphone but asks about something the catalog does not hold."""
    from torqva.intelligence import copilot_support as cs
    comp = resolve_component(question)
    alias = set(cs.terms(" ".join(_alias_weights().get(comp["id"], {}).keys()))) if comp else set()
    rest = [t for t in cs.content_terms(question) if t not in alias and t not in _IGNORED and not any(t == cs.stem(a) for a in _IGNORED)]
    if not rest:
        return True
    have = set(cs.terms(result["text"]))
    low = result["text"].lower()
    return sum(1 for t in rest if t in have or (t.isdigit() and t in low)) / len(rest) >= 0.5      # "LED 3" is written "LED3" in the pin table: a digit counts when the answer contains it


def answer(question: str, mode: str, diag: Any) -> Optional[Dict[str, Any]]:
    """The deterministic answer, or None when the question does not resolve to specific data (the caller then uses the documents)."""
    r = _answer(question, mode, diag)
    if r is not None and r["topic"] in ("capability", "pin") and not _answers_the_question(question, r):
        return None
    return r


def _answer(question: str, mode: str, diag: Any) -> Optional[Dict[str, Any]]:
    q = (question or "").strip()
    if not q or len(q) > 300:
        return None
    qn = _norm(q)
    try:
        r = state_answer(q, mode, diag)
        if r:
            return r
        if _STATUS_Q.search(qn) and not re.search(r"firmware|version|profile|protocol|wiring", qn):   # "is the ESP32 connected", "is the motor running": the live-status path answers those
            return None
        for fn in (lambda: wrong_variant_answer(q), lambda: not_fitted_answer(q) if re.search(r"\b(?:gpio|pin|fitted|is there|have|has|input|on the)\b", qn) else None,
                   lambda: firmware_answer(q, mode, diag)):
            r = fn()
            if r:
                return r
        if _PIN_INTENT.search(qn):
            r = pin_answer(q)
            if r:
                return r
        r = sensor_list_answer(q)
        if r:
            return r
        return capability_answer(q)
    except Exception:                                                                    # noqa: BLE001 - never let a lookup failure break the chat; the documents path answers instead
        return None
