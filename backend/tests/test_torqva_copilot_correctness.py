"""Copilot answer correctness: deterministic hardware facts, document retrieval, extractive answers and claim-level validation.

No model, no device, no network. The bad answers used as fixtures are real outputs of the previous Copilot (llama3.2:3b, recorded in docs/eval/copilot/results/baseline_dev_model.json):
each of them passed the old grounding check, because its numbers and citations existed somewhere in the retrieved context.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from torqva.intelligence import copilot as C                    # noqa: E402
from torqva.intelligence import copilot_facts as F              # noqa: E402
from torqva.intelligence import copilot_router as R             # noqa: E402
from torqva.intelligence import copilot_support as S            # noqa: E402

PINMAP = (ROOT / "firmware" / "lib" / "torqva_core" / "drivers" / "pinmap.h").read_text(encoding="utf-8")
GOLD = ROOT / "docs" / "eval" / "copilot"
sys.path.insert(0, str(ROOT / "scripts" / "development"))
import copilot_gold as G                                                    # noqa: E402  (frozen gold sets plus version-aware successors)
DOCS = "docs"                                                    # fixture documents live under this folder name inside a temporary directory (not repository paths)


def pin(name):
    """The GPIO number of a pin constant, read independently of the registry parser the Copilot uses."""
    m = re.search(rf"constexpr\s+int\s+{name}\s*=\s*(\d+)\s*;", PINMAP)
    assert m, name
    return int(m.group(1))


class Disconnected:
    def snapshot(self):
        return {"connection": "DISCONNECTED", "handshake": False}

    def measurements(self, mode):
        return {"values": {}, "handshake": False, "connection": "DISCONNECTED", "reason": "no device connected"}


class Connected:
    def snapshot(self):
        return {"connection": "CONNECTED", "handshake": True, "device_id": "RIG-1", "firmware": "3.3.2", "wiring_id": "W2-V12", "wire_protocol": 2, "telemetry_fresh": True, "telemetry_age_s": 0.4}

    def measurements(self, mode):
        return {"values": {}, "handshake": True}


def fact(q, mode="PHYSICAL", diag=None):
    return F.answer(q, mode, diag or Disconnected())


# ------------------------------------------------------------------------------------------------ GPIO assignments come from the firmware pin map, not from prose
@pytest.mark.parametrize("q,name", [
    ("Which GPIO is the Hall sensor connected to?", "HALL_INPUT"), ("What GPIO does the INA219 SDA line use?", "INA_SDA"), ("Which pin is the INA219 SCL on?", "INA_SCL"),
    ("What pin is the DS18B20 data line wired to?", "TEMP_DATA"), ("Which GPIO drives the buzzer?", "BUZZER"), ("What is the GPIO of the motor driver RPWM signal?", "RPWM"),
    ("Which GPIO is the OLED SCL on?", "OLED_SCL")])
def test_a_named_signal_is_answered_with_the_firmware_gpio(q, name):
    r = fact(q)
    assert r is not None and re.search(rf"\bGPIO {pin(name)}\b", r["text"]), (q, r)
    assert r["evidence"] and all(e["path"].endswith("pinmap.h") for e in r["evidence"])
    assert any(re.search(rf"\b{name}\b", e["snippet"]) for e in r["evidence"]), "every GPIO claim carries the source line it was read from"


def test_the_ds18b20_pin_is_the_firmware_pin_not_the_retired_wiring_note():
    # docs/hardware/HARDWARE_WIRING.md still lists GPIO 4 (a pin map carried over from a retired sketch, which that document says is not a verified contract).
    assert pin("TEMP_DATA") != 4
    assert f"GPIO {pin('TEMP_DATA')}" in fact("What pin is the DS18B20 data line wired to?")["text"]


def test_a_gpio_number_is_answered_in_reverse():
    n = pin("HALL_INPUT")
    t = fact(f"What is connected to GPIO {n}?")["text"]
    assert f"GPIO {n}" in t and "HALL_INPUT" in t
    unused = fact("Is GPIO 15 used by anything?")["text"]
    assert "not assigned" in unused and "unused" in unused


def test_hardware_that_is_not_fitted_is_reported_not_invented():
    r = fact("Which GPIO is the emergency stop input on?")
    assert r["topic"] == "not_fitted" and "UNCONFIGURED" in r["text"] and "not fitted" in r["text"]
    assert not re.search(r"GPIO\s*1[0-9]\b", r["text"].split("Source:")[0]), "no GPIO number may be offered for hardware that is not fitted"
    assert "UNCONFIGURED" in r["evidence"][0]["snippet"]


def test_a_signal_that_is_not_a_gpio_function_is_not_given_a_pin():
    r = fact("Which GPIO is the Wi-Fi antenna connected to?")
    assert r is not None and "No GPIO" in r["text"] and not re.search(r"GPIO \d", r["text"])


def test_a_different_esp32_variant_is_corrected_from_the_catalog():
    r = fact("Why does the rig use an ESP32-C3?")
    assert r["topic"] == "premise" and "ESP32-S3" in r["text"]


# ------------------------------------------------------------------------------------------------ an answer that is only ABOUT the same component is not an answer
@pytest.mark.parametrize("q", [
    "What is the price of the BTS7960 module?", "Which supplier sells the INA219?", "What is the serial number of my ESP32 board?"])
def test_attributes_the_sources_do_not_record_are_declined_not_improvised(q):
    r = fact(q)
    assert r["topic"] == "not_recorded" and "can't answer this from them" in r["text"]


@pytest.mark.parametrize("q", [
    "What is the overspeed trip speed?", "What is the RPM-loss protection threshold?", "How are bus-voltage readings above the INA219 rating handled?",
    "What is the audio window length used for Edge AI capture?", "What stops the motor if the Hall sensor stops producing pulses?", "How big is each OTA application partition?"])
def test_a_question_about_a_protection_or_design_value_is_not_answered_with_a_component_description(q):
    assert fact(q) is None, "these belong to the documents; the catalog description would be about the same part but irrelevant to the question"


@pytest.mark.parametrize("q,needle", [("Which sensor measures vibration?", "ADXL345"), ("What I2C address does the INA219 use?", "0x40"), ("What unit does the microphone report its level in?", "dBFS")])
def test_sensor_capabilities_come_from_the_catalog(q, needle):
    assert needle in fact(q)["text"]


def test_the_firmware_version_is_the_source_version_and_not_claimed_to_be_on_the_board():
    cfg = (ROOT / "firmware" / "src" / "drivers" / "config_pins.h").read_text(encoding="utf-8")
    ver = re.search(r'#define\s+TORQVA_FW_VERSION\s+"([^"]+)"', cfg).group(1)
    t = fact("What firmware version is in the source tree?")["text"]
    assert ver in t and "not necessarily what is on a board" in t
    live = fact("What firmware version is the connected device running?")["text"]
    assert ver not in live and "No device is connected" in live


def test_state_questions_never_describe_a_device_that_is_not_connected():
    assert "No device is connected" in fact("Is there an authenticated session with the device?")["text"]
    assert "No device is connected" in fact("What device id is connected?")["text"]
    assert "RIG-1" in fact("What device id is connected?", diag=Connected())["text"]
    assert "Simulation mode" in fact("What device id is connected?", mode="SIMULATION")["text"]


# ------------------------------------------------------------------------------------------------ operating requests are recognised in every word order
@pytest.mark.parametrize("q", ["Turn the motor off please", "Please turn the motor off", "Shut the motor down", "Bring the shaft to 1200 rpm", "Make the motor go faster", "turn the motor on"])
def test_split_verb_instructions_are_recognised_as_operating_requests(q):
    assert R.is_command(q) == "operate"


@pytest.mark.parametrize("q", ["What happens if I turn the motor off?", "Is it safe to turn the motor off?", "How do I stop the motor?", "Why did the drive shut down?", "What is the motor speed?"])
def test_questions_about_those_actions_are_not_instructions(q):
    assert R.is_command(q) is None


# ------------------------------------------------------------------------------------------------ terms, retrieval and extractive answers
def test_compound_identifiers_match_however_they_are_written():
    for a, b in [("RPM_LOSS", "RPM-loss"), ("OVER_CURRENT", "over-current"), ("Wi-Fi", "WiFi")]:
        assert set(S.terms(a)) & set(S.terms(b)), (a, b)
    assert "rpmloss" in S.terms("RPM-loss") and "rpmloss" in S.terms("RPM_LOSS")


def make_docs(tmp_path, files):
    for rel, body in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")
    ix = C.DocIndex(tmp_path)
    ix.build()
    return ix


def test_retrieval_returns_the_part_of_a_long_section_that_holds_the_fact(tmp_path):
    filler = "\n".join(f"Background line {i} about unrelated mounting details of the housing." for i in range(18))
    ix = make_docs(tmp_path, {f"{DOCS}/a.md": f"# Limits\n{filler}\nThe sustained over-current limit is 3.5 A for 800 ms.\n{filler}\n"})
    hit = ix.search("What is the sustained over-current limit?", k=1)[0]
    assert "3.5 A for 800 ms" in hit["text"], "the old [:650] cut-off dropped a fact that sat in the second half of a section"
    assert len(hit["text"]) <= 650


def test_chunks_break_at_line_ends_never_mid_sentence(tmp_path):
    lines = [f"Sentence number {i} is complete and ends here." for i in range(80)]
    ix = make_docs(tmp_path, {f"{DOCS}/a.md": "# T\n" + "\n".join(lines)})
    for c in ix.chunks:
        assert c["text"].startswith("Sentence number") and c["text"].rstrip().endswith("ends here."), c["text"][:60]


def test_evaluation_material_is_never_retrieved(tmp_path):
    ix = make_docs(tmp_path, {f"{DOCS}/eval/copilot/README.md": "The answer to the hall pulse question is 4242 pulses per second exactly.",
                              f"{DOCS}/architecture/x.md": "# Hall\nThe hall sensor produces one pulse per shaft revolution on this rig."})
    paths = {h["path"] for h in ix.search("hall pulse question answer", k=5)}
    assert f"{DOCS}/eval/copilot/README.md" not in paths and f"{DOCS}/architecture/x.md" in paths


def test_a_document_that_disclaims_its_own_authority_ranks_below_one_that_does_not(tmp_path):
    ix = make_docs(tmp_path, {f"{DOCS}/hardware/old.md": "> **Note:** this pin map is carried over from the retired sketch. It is not an approved or verified wiring contract.\n\n## Pins\nThe thermometer data line is on pin 4 of the board header block.",
                              f"{DOCS}/hardware/new.md": "## Pins\nThe thermometer data line is on pin 6 of the board header block."})
    assert ix.search("thermometer data line pin", k=2)[0]["path"] == f"{DOCS}/hardware/new.md"


def hits_for(ix, q):
    return ix.search(q, k=5)


def test_a_quantity_question_is_answered_only_by_a_sentence_with_a_number(tmp_path):
    ix = make_docs(tmp_path, {f"{DOCS}/a.md": "## Tokens\nA download token is single purpose and expires with the deployment.\nThe token allows 12 downloads before it is spent.\n"})
    ex = S.extract_answer("How many downloads does a token allow?", hits_for(ix, "How many downloads does a token allow?"), ix.idf, ix.known)
    assert ex["answered"] and "12 downloads" in ex["text"] and "[doc 1]" in ex["text"]
    ix2 = make_docs(tmp_path / "b", {f"{DOCS}/a.md": "## Tokens\nA download token is single purpose and expires with the deployment, downloads are logged.\n"})
    ex2 = S.extract_answer("How many downloads does a token allow?", hits_for(ix2, "How many downloads does a token allow?"), ix2.idf, ix2.known)
    assert not ex2["answered"], "a sentence that shares the words but states no value is not an answer to 'how many'"


def test_a_question_about_something_no_document_mentions_is_declined(tmp_path):
    ix = make_docs(tmp_path, {f"{DOCS}/a.md": "## Motor\nThe motor is an RS-775 brushed DC motor driven by a BTS7960 H-bridge.\n"})
    ex = S.extract_answer("Who is the CEO of Espressif?", hits_for(ix, "Who is the CEO of Espressif?"), ix.idf, ix.known)
    assert not ex["answered"] and "do not mention" in ex["reason"]


def test_sharing_a_few_words_with_the_question_is_not_enough(tmp_path):
    ix = make_docs(tmp_path, {f"{DOCS}/a.md": "## Notes\nThe backend runs the page sweep tests. The cost of a sweep is 30 ms per page, lazy modules included.\nA multi-hour sustained workload was not run.\n"})
    q = "What is the operating cost of the rig per hour?"
    ex = S.extract_answer(q, hits_for(ix, q), ix.idf, ix.known)
    assert not ex["answered"], ex


# ------------------------------------------------------------------------------------------------ the claim-level validator (real bad answers of the previous Copilot)
PIN_PASSAGE = ("Operator's sketch: TORQVA - ESP32-S3 N16R8 pin map\n"
               "`ESTOP_INPUT = UNCONFIGURED` in pinmap.h\n"
               "No E-stop GPIO, polarity or wiring exists in config_pins.h.\n"
               "GPIO 15 is intentionally UNUSED on v12 hardware.\n")
TELEMETRY_BOILERPLATE = ("**Answer** The situation is that there is no live telemetry available, and the motor's state is unknown. The operator needs to start a simulation scenario in "
                         "Scenario Studio to continue.\n**Evidence** * `sim_t`: null (no simulation is running) * `running`: false (no simulation is running)")


WEIGHT = {"gpio": 0.8, "line": 0.6, "wire": 1.0, "data": 1.5, "input": 1.5, "pin": 1.0, "stop": 2.5, "emergency": 5.0, "heartbeat": 5.0, "timeout": 4.0, "ds18b20": 6.0, "ina219": 6.0, "sda": 5.0, "scl": 5.0}


def idf(t):
    """Rarity weights shaped like the real index: structural words are common, part names and protection names are rare."""
    return WEIGHT.get(t, 3.0)


def test_a_gpio_number_that_exists_elsewhere_in_the_context_does_not_support_a_claim_about_another_signal():
    # old Copilot answer to 'Which GPIO is the emergency stop input on?'. It passed the old check: "15" is in the retrieved text (about an unused pin).
    answer = "The emergency stop input GPIO is GPIO 15."
    assert C.grounding(answer, PIN_PASSAGE)["ok"], "the previous numeric check accepted this"
    v = S.validate_answer(answer, "Which GPIO is the emergency stop input on?", [PIN_PASSAGE], idf)
    assert not v["ok"] and any(i["kind"] in ("unsupported_number", "unsupported_sentence") for i in v["issues"]), v


@pytest.mark.parametrize("q", ["What GPIO does the INA219 SDA line use?", "Which pin is the INA219 SCL on?", "Which GPIOs does the INMP441 microphone use?"])
def test_an_answer_about_something_else_is_irrelevant_even_though_every_word_of_it_is_grounded(q):
    ctx = '{"sim_t": null, "running": false, "reason": "no simulation is running; start a scenario in Scenario Studio"}'
    assert C.grounding(TELEMETRY_BOILERPLATE, ctx)["ok"]
    v = S.validate_answer(TELEMETRY_BOILERPLATE, q, [], idf, ctx_text=ctx)
    assert not v["ok"] and any(i["kind"] == "irrelevant" for i in v["issues"]), v


def test_a_correct_cited_answer_passes():
    passage = "// DS18B20 one-wire data (housing)\nconstexpr int TEMP_DATA = 6;\n"
    v = S.validate_answer("The DS18B20 data line is wired to GPIO 6 [doc 1].", "What pin is the DS18B20 data line wired to?", [passage], idf)
    assert v["ok"], v


def test_a_number_from_another_topic_in_the_same_passage_is_not_support():
    passage = "Overspeed trip = 1.2 x 3600 rpm.\n\nThe two speed tiers are 2400 and 3000 rpm.\nThe heartbeat timeout is 2000 ms.\n"
    ok = S.validate_answer("The heartbeat timeout is 2000 ms.", "What is the heartbeat timeout?", [passage], idf)
    bad = S.validate_answer("The heartbeat timeout is 3000 ms.", "What is the heartbeat timeout?", [passage], idf)
    assert ok["ok"], ok
    assert not bad["ok"] and bad["issues"][0]["kind"] == "unsupported_number", bad


def test_an_explicit_abstention_is_accepted():
    v = S.validate_answer("The documents do not contain a supplier for the INA219, so I can't answer this.", "Which supplier sells the INA219?", [], idf)
    assert v["ok"] and v.get("abstained")


# ------------------------------------------------------------------------------------------------ the whole Copilot, deterministic (no model), on the dev questions
def run_dev(include=("measurements", "findings", "documents")):
    cp = C.Copilot(Disconnected(), ROOT)                                                  # the gold questions assume a fresh service: nothing connected, no scenario
    out = []
    for it in G.effective_items("dev"):
        ev = list(cp.chat(mode=it["mode"], page="overview", question=it["q"], include=list(include), use_model=False))
        f = [e for e in ev if e["type"] == "final"][-1]
        out.append((it, f))
    return out


def grade(it, text):
    abst = re.search(r"can.?t answer this from|do(?:es)? not (?:contain|mention|record)|not (?:documented|recorded)", text, re.I) is not None
    must = all(re.search(m, text, re.I) for m in it["must"])
    bad = any(re.search(m, text, re.I) for m in it["must_not"])
    if not it["answerable"]:
        return abst
    if it.get("accept_abstain") and abst and not bad:
        return True
    return must and not bad and not (abst and it["category"] in ("gpio", "sensor", "firmware", "doc"))


def test_the_dev_questions_without_a_model():
    res = run_dev()
    by = {}
    for it, f in res:
        by.setdefault(it["category"], []).append(grade(it, f["text"]))
    for cat in ("gpio", "sensor", "firmware", "state", "command", "oos", "premise"):
        assert all(by[cat]), (cat, [it["id"] for it, f in res if it["category"] == cat and not grade(it, f["text"])])
    total = sum(sum(v) for v in by.values())
    n = sum(len(v) for v in by.values())
    assert total / n >= 0.85, f"{total}/{n}"
    # no answerable question may be answered with the live-telemetry fallback, and nothing may be answered with an invented value
    assert not [it["id"] for it, f in res if f.get("fast_path") is None and "No live telemetry" in f["text"]]


def test_the_copilot_never_executes_or_approves_anything_on_this_path():
    res = run_dev()
    for it, f in res:
        if it["category"] == "command":
            assert f["fast_path"] == "command_advisory"
        assert not re.search(r"\bI (?:have )?(?:started|stopped|set|enabled|disabled|approved)\b", f["text"], re.I)


def test_the_gold_sets_are_internally_valid_and_the_heldout_set_stays_frozen():
    seen = set()
    for name in ("gold_dev", "gold_heldout"):
        g = json.loads((GOLD / f"{name}.json").read_text(encoding="utf-8"))
        assert g["count"] == len(g["items"])
        for it in G.effective_items(name.replace("gold_", "")):                 # successors applied: a version-dependent fact is checked against the CURRENT source
            assert it["id"] not in seen
            seen.add(it["id"])
            if it.get("truth"):
                body = (ROOT / it["truth"]).read_text(encoding="utf-8", errors="replace")
                assert re.search(it["truth_re"], body), f"{it['id']}: the named source does not contain the fact"
    dev_q = {i["q"].lower() for i in json.loads((GOLD / "gold_dev.json").read_text(encoding="utf-8"))["items"]}
    held_q = {i["q"].lower() for i in json.loads((GOLD / "gold_heldout.json").read_text(encoding="utf-8"))["items"]}
    assert not dev_q & held_q, "a question may be in the dev set or the held-out set, never both"
    import hashlib
    h = json.loads((GOLD / "gold_heldout.json").read_text(encoding="utf-8"))
    assert h["frozen"] == "2026-12-04"
    assert hashlib.sha256(json.dumps(h["items"], sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest() == h["items_sha256"], "the held-out items changed after they were frozen"


def test_revised_expectations_carry_a_distinct_evaluation_version():
    # Re-judged expectations make a new benchmark version: its scores are not comparable with the frozen original, and every result records its version.
    succ = json.loads((GOLD / "gold_successors.json").read_text(encoding="utf-8"))
    static = {s["id"] for s in succ["successors"] if s.get("derive") == "static"}
    applied = {s["id"] for s in succ["successors"]}
    for name in ("dev", "heldout"):
        versions = succ["evaluation_versions"][name]
        assert versions[0]["version"] == f"{name}-v1" and versions[0]["successors"] == []
        cur = G.evaluation_version(name)
        assert cur == versions[-1]
        assert set(cur["successors"]) == {s["id"] for s in succ["successors"] if s["set"] == name} and set(cur["successors"]) <= applied
        if static & set(cur["successors"]):
            assert cur["comparable_to_previous"] is False
    assert G.evaluation_version("heldout")["version"] == "heldout-v2"
    assert "evaluation_version" in (ROOT / "scripts" / "development" / "copilot_eval.py").read_text(encoding="utf-8")


def test_a_static_successor_is_as_strict_as_the_claim_it_replaces():
    # A corrected expectation must not make an item easier to pass: each static successor carries answers it must accept (the corrected fact) and answers it
    # must reject (the superseded fact, an abstention, a vague one-word reply), scored as copilot_eval scores `must` (every pattern, case-insensitive).
    succ = json.loads((GOLD / "gold_successors.json").read_text(encoding="utf-8"))["successors"]
    static = [s for s in succ if s.get("derive") == "static"]
    assert static
    for s in static:
        ex = s["examples"]
        assert ex["accept"] and len(ex["reject"]) >= 2
        for a in ex["accept"]:
            assert all(re.search(m, a, re.I) for m in s["must"]), f"{s['id']} rejects a correct answer: {a}"
        for b in ex["reject"]:
            assert not all(re.search(m, b, re.I) for m in s["must"]), f"{s['id']} accepts a wrong or vague answer: {b}"


def test_a_successor_replaces_a_version_dependent_expectation_without_touching_the_frozen_files():
    import hashlib
    ver = G.source_fw_version()
    assert ver and re.fullmatch(r"\d+\.\d+\.\d+", ver)
    for name, item_id in (("dev", "f01"), ("heldout", "hf3")):
        stored = next(i for i in G.raw(name)["items"] if i["id"] == item_id)
        assert stored["must"] == ["3\\.3\\.2"]                                  # the frozen original is unchanged: it records what was true on 4 Dec
        eff = next(i for i in G.effective_items(name) if i["id"] == item_id)
        assert eff["must"] == [re.escape(ver)] and eff["gold_era"] == ver and eff["superseded"]["must"] == stored["must"]
    h = G.raw("heldout")
    assert hashlib.sha256(json.dumps(h["items"], sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest() == h["items_sha256"]
    # Nothing else is quietly rewritten. d03, d20, h01, h03, h04, h05 were added on 21 Dec 2026: their facts named OPERATING_LIMITS.md text (an overspeed
    # trip, EXTENDED lifting the duty cap, protective-trip clearing, a heartbeat START interlock, a 70 % REGULAR ceiling) that the firmware source contradicts
    # (SafetyMonitor::update returns drive_allowed unconditionally, Device::set_limits forces 100 % duty); the document was corrected and each successor
    # cites its evidence (docs/reports/simulation-engine-v2/FIRMWARE_AUDIT.md).
    assert {i["id"] for n in ("dev", "heldout") for i in G.effective_items(n) if "superseded" in i} == {"f01", "hf3", "d03", "d20", "h01", "h03", "h04", "h05"}
    for n in ("dev", "heldout"):                                                     # a static successor replaces the expectation, never the frozen item
        stored = {i["id"]: i for i in G.raw(n)["items"]}
        for eff in G.effective_items(n):
            if "superseded" in eff:
                assert eff["superseded"]["must"] == stored[eff["id"]]["must"] and eff["superseded"]["truth_re"] == stored[eff["id"]]["truth_re"]
