"""Documented wiring in the hardware registry: every power, ground, passive and motor-power entry is quoted verbatim from a tracked doc, is labelled as
not verified, names only known components, and never introduces a GPIO number (signal connections stay in the firmware pin table).

No hardware, no serial port, no network. The route is exercised through a TestClient against a service whose state files live in tmp_path.
"""
import hashlib
import re
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent))

from torqva.access.auth import TokenAuth
from torqva.api.routes import create_router
from torqva.device import hardware_registry as hr
from torqva.service import SimulationService

REPO = Path(__file__).resolve().parents[2]
ALLOWED_SOURCES = {"docs/architecture/PROJECT_OVERVIEW.md", "docs/hardware/TORQVA_WIRING.md"}
# The keys pin_table() returned before the documented wiring was added; they must stay exactly as they were.
PRE_EXISTING_KEYS = {"source", "rows", "findings", "free_gpios", "gpios", "not_fitted", "reserved_reasons", "classes", "board", "errors", "warnings"}
_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*$")


def _wiring():
    return hr.pin_table()["wiring"]


def _sources(node, where="wiring"):
    """Every {path, section, quote} dict in the wiring, with where it sits."""
    if isinstance(node, dict):
        if set(node) == {"path", "section", "quote"}:
            yield where, node
            return
        for k, v in node.items():
            yield from _sources(v, f"{where}.{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from _sources(v, f"{where}[{i}]")


def _keys(node):
    if isinstance(node, dict):
        for k, v in node.items():
            yield k
            yield from _keys(v)
    elif isinstance(node, list):
        for v in node:
            yield from _keys(v)


def _section_body(text, section):
    """The text under the heading whose title is ``section``, up to the next heading of the same or a higher level (fenced code is not a heading)."""
    lines = text.splitlines()
    fenced = False
    start = level = None
    for i, line in enumerate(lines):
        if line.lstrip().startswith("```"):
            fenced = not fenced
            continue
        m = None if fenced else _HEADING.match(line)
        if not m:
            continue
        if start is None and m.group(2) == section:
            start, level = i + 1, len(m.group(1))
        elif start is not None and len(m.group(1)) <= level:
            return "\n".join(lines[start:i])
    assert start is not None, f"no heading {section!r}"
    return "\n".join(lines[start:])


def _component_ids(w):
    return {c["id"] for c in hr.CATALOG} | {c["id"] for c in w["components_extra"]}


# (a) + (b): verbatim quotes, from the allowed docs only, inside the cited section
def test_every_quote_occurs_verbatim_in_its_doc_and_section():
    w = _wiring()
    found = list(_sources(w))
    assert len(found) >= 20, found
    texts = {}
    for where, s in found:
        assert s["path"] in ALLOWED_SOURCES, (where, s["path"])
        assert s["quote"] and s["section"], where
        text = texts.setdefault(s["path"], (REPO / s["path"]).read_text(encoding="utf-8"))
        assert s["quote"] in text, (where, s["quote"])
        assert s["quote"] in _section_body(text, s["section"]), (where, s["section"], s["quote"])


def test_every_net_member_passive_cable_and_unknown_carries_a_source():
    w = _wiring()
    items = [m for n in w["nets"] for m in n["members"]] + [n["origin"] for n in w["nets"]] + w["nets"] + w["passives"] + w["motor_power"]["cables"] + w["unknowns"]
    for it in items:
        assert set(it["source"]) == {"path", "section", "quote"}, it
    assert set(w["sources"]) == ALLOWED_SOURCES


def test_the_historical_hardware_wiring_table_is_never_cited():
    for where, s in _sources(_wiring()):
        assert "HARDWARE_WIRING" not in s["path"], where
    assert all("HARDWARE_WIRING" not in p for p in _wiring()["sources"])


# (c)
def test_wiring_is_labelled_documented_and_not_verified():
    w = _wiring()
    assert w["status"] == "documented_not_verified"
    assert "NOT VERIFIED" in w["text"] and "firmware records no power or ground connection" in w["text"]
    assert w["breadboard"]["documented"] is False and "illustrative" in w["breadboard"]["text"]
    assert "NOT VERIFIED" in w["motor_power"]["note"]


# (d)
def test_every_member_and_terminal_names_a_known_component():
    w = _wiring()
    ids = _component_ids(w)
    net_ids = {n["id"] for n in w["nets"]}
    ends = []
    for n in w["nets"]:
        ends += [n["origin"]] + n["members"]
    for p in w["passives"]:
        assert p["ends"], p["id"]
        for e in p["ends"]:
            if "net" in e:
                assert e["net"] in net_ids, (p["id"], e)
            else:
                ends.append(e)
    for c in w["motor_power"]["cables"]:
        ends += [c["from"], c["to"]]
        assert c["net"] is None or c["net"] in net_ids, c["id"]
    ends += w["unknowns"]
    for e in ends:
        assert e["component"] in ids, e
    assert set(w["motor_power"]["members"]) <= ids
    # the supply is documented, not detectable: it is never added to the inventory catalog
    assert "psu" not in {c["id"] for c in hr.CATALOG}
    assert [c["id"] for c in w["components_extra"]] == ["psu"] and w["components_extra"][0]["kind"] == "supply"


# (e)
def test_no_wiring_entry_introduces_a_gpio_number():
    w = _wiring()
    assert not [k for k in _keys(w) if "gpio" in str(k).lower()]
    pin_names = {r["pin_name"] for r in hr.pin_table()["rows"]}
    for p in w["passives"]:
        for e in p["ends"]:
            if "pin_name" in e:
                assert e["pin_name"] in pin_names, (p["id"], e)
    # nothing but the quotes may mention a GPIO number (a quote is the doc's own words)
    for where, text in _strings(w):
        if ".quote" not in where:
            assert not re.search(r"\bGPIO\s*\d", text), (where, text)


def _strings(node, where="wiring"):
    if isinstance(node, dict):
        for k, v in node.items():
            yield from _strings(v, f"{where}.{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from _strings(v, f"{where}[{i}]")
    elif isinstance(node, str):
        yield where, node


# (f)
def test_a3144_vcc_is_unknown_and_in_no_net():
    w = _wiring()
    assert any(u["component"] == "a3144" and u["terminal"] == "VCC" and "NOT VERIFIED" in u["text"] for u in w["unknowns"])
    for n in w["nets"]:
        assert not [m for m in n["members"] if m["component"] == "a3144" and m["terminal"] == "VCC"], n["id"]
        assert not (n["origin"]["component"] == "a3144")
    for c in w["motor_power"]["cables"]:
        assert {"component": "a3144", "terminal": "VCC"} not in (c["from"], c["to"])


def test_the_drive_path_contradiction_is_stated_and_no_driver_to_motor_cable_is_invented():
    w = _wiring()
    cables = w["motor_power"]["cables"]
    assert not [c for c in cables if c["from"]["component"] == "bts7960" and c["to"]["component"] == "motor"]
    assert not [c for c in cables if c["to"]["component"] == "bts7960" and c["from"]["component"] == "motor"]
    unknown = {(u["component"], u["terminal"]) for u in w["unknowns"]}
    assert {("bts7960", "M+"), ("bts7960", "M−"), ("ina219", None)} <= unknown
    assert any(u["component"] == "ina219" and "NOT VERIFIED" in u["text"] and "order" in u["text"] for u in w["unknowns"])
    assert any(c["from"] == {"component": "ina219", "terminal": "VIN−"} and c["to"] == {"component": "motor", "terminal": "+"} for c in cables)


def test_a_terminal_listed_as_unknown_is_never_drawn_connected():
    """An unknown with a terminal means 'drawn unconnected'; component-level notes (terminal None) carry no such meaning."""
    w = _wiring()
    connected = set()
    for n in w["nets"]:
        for e in [n["origin"]] + n["members"]:
            connected.add((e["component"], e["terminal"]))
    for c in w["motor_power"]["cables"]:
        connected |= {(c["from"]["component"], c["from"]["terminal"]), (c["to"]["component"], c["to"]["terminal"])}
    for p in w["passives"]:
        connected |= {(e["component"], e["terminal"]) for e in p["ends"] if "component" in e}
    for u in w["unknowns"]:
        if u["terminal"] is not None:
            assert (u["component"], u["terminal"]) not in connected, u


def test_terminal_names_write_minus_as_u2212_like_the_contract():
    w = _wiring()
    terms = []
    for n in w["nets"]:
        terms += [e["terminal"] for e in [n["origin"]] + n["members"]]
    for c in w["motor_power"]["cables"]:
        terms += [c["from"]["terminal"], c["to"]["terminal"]]
    terms += [e["terminal"] for p in w["passives"] for e in p["ends"] if "terminal" in e]
    terms += [u["terminal"] for u in w["unknowns"] if u["terminal"]]
    assert not [t for t in terms if "-" in t]
    assert {"VIN−", "−", "B−", "M−"} <= set(terms) and all("−" in t for t in ("VIN−", "B−", "M−"))


def test_the_documented_wiring_is_a_fresh_copy_each_call():
    a = hr.pin_table()["wiring"]
    a["nets"].clear()
    assert hr.pin_table()["wiring"]["nets"]


# (h)
def test_pin_table_keeps_every_pre_existing_key_and_only_adds_wiring():
    t = hr.pin_table()
    assert set(t) == PRE_EXISTING_KEYS | {"wiring"}


# (g)
def _entry(token, user, role):
    return {"sha256": hashlib.sha256(token.encode()).hexdigest(), "user": user, "role": role}


@pytest.fixture()
def client(tmp_path, monkeypatch):
    for k, f in (("TORQVA_HARDWARE_FILE", "hw.json"), ("TORQVA_CALIBRATION_FILE", "cal.json"), ("TORQVA_NETWORKS_FILE", "net.json"), ("TORQVA_SECRETS_DIR", "sec"),
                 ("TORQVA_DEVICE_CONFIG_FILE", "dc.json"), ("TORQVA_DEVICE_KEYS_FILE", "keys.json"), ("TORQVA_PROVISIONING_HISTORY", "ph.json")):
        monkeypatch.setenv(k, str(tmp_path / f))
    app = FastAPI()
    app.include_router(create_router(SimulationService(), TokenAuth([_entry("v", "vera", "viewer")])))
    return TestClient(app)


def test_pins_route_returns_the_documented_wiring_to_a_viewer(client):
    r = client.get("/api/torqva/hardware/pins", headers={"Authorization": "Bearer v"})
    assert r.status_code == 200
    j = r.json()
    assert j["wiring"] == hr.pin_table()["wiring"]
    assert j["wiring"]["status"] == "documented_not_verified"
    assert PRE_EXISTING_KEYS <= set(j)
