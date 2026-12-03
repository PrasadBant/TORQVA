"""Copilot answers about the Edge Neural AI: real artifacts, a stubbed edge service, no language model, no device, offline.

Each question type is answered in code from the model artifact, the evaluation file and the (stubbed) live overview / history / signal. The tests
assert the key facts and that forbidden claims never appear.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from torqva.edge_ai import registry as R  # noqa: E402
from torqva.intelligence import copilot as C  # noqa: E402
from torqva.intelligence import copilot_edge as E  # noqa: E402
from test_torqva_copilot_router import FakeDiag, final  # noqa: E402

pytestmark = pytest.mark.skipif("ea-0.1.0" not in R.versions(), reason="no Edge AI artifact (python -m torqva.edge_ai.pipeline)")

ADV = "advisory"
FORBIDDEN = [r"probabilit", r"fault (?:is |was )?confirmed", r"\bdefinitely\b", r"safe to run"]


def reading(src="simulated_input", state="ANOMALY", code=4, score=2.6, rpm=1800.0, bands=True, version="ea-sim-0.1.0", quality="OK", bin_=2):
    base = {"edge_ai_available": True, "edge_anomaly_score": score, "edge_anomaly_threshold": 0.31, "edge_anomaly_state": state, "edge_state_code": code, "edge_severity": 1,
            "edge_rpm": rpm, "edge_speed_bin": bin_, "edge_input_quality": quality, "edge_model_version": version, "edge_execution_source": src}
    if bands:
        sig = R.load(version).meta["healthy_signature"][str(bin_)]
        b = list(sig["band_db_mean"])
        b[9] += 12.0                                           # one band far above its healthy mean
        base["band_db"] = b
    return base


class StubEdge:
    """Only the read-only accessors the Copilot may use; anything else raises, so a command path would fail loudly."""
    ALLOWED = {"overview", "history", "signal", "models"}

    def __init__(self, mode_src="simulated_input", rd=None, rows=None, available=True, signal=None, deployed=None, reason="no simulation is running"):
        self.src, self.rd, self.available, self.reason = mode_src, rd, available, reason
        self.rows, self.sig, self.deployed = rows, signal, deployed or []
        self.calls = []

    def __getattr__(self, name):
        raise AssertionError(f"Copilot touched a non-read-only Edge AI accessor: {name}")

    def overview(self, mode):
        self.calls.append("overview")
        if not self.available:
            return {"available": False, "mode": mode, "reason": self.reason, "execution_source": "unavailable"}
        return {"available": True, "mode": mode, "execution_source": self.src, "reading": self.rd or reading(self.src), "advisory": ADV}

    def history(self, mode, n=240):
        self.calls.append("history")
        return {"available": True, "mode": mode, "execution_source": self.src, "time_unit": "simulated_s", "rows": self.rows or []}

    def signal(self, mode):
        self.calls.append("signal")
        return self.sig or {"available": False, "reason": "no fresh microphone summary from the device"}

    def models(self):
        self.calls.append("models")
        return {"available": True, "models": [], "physically_deployed_versions": self.deployed}


def rows_rising():
    sc = [0.6, 0.7, 0.65, 0.7, 0.6, 0.75, 0.7, 0.65, 0.8, 1.4, 2.2, 2.6]
    return [{"t": float(i), "score": s, "state": "NORMAL", "state_code": 2 if s < 1 else 4, "threshold": None, "rpm": 1800.0, "quality": "OK"} for i, s in enumerate(sc)]


def ask(q, edge=None, mode="SIMULATION", page="overview", judge=False):
    cp = C.Copilot(FakeDiag(), ROOT)
    if edge is not None:
        cp.edge_provider = lambda: edge
    ev = list(cp.chat(mode=mode, page=page, question=q, include=["measurements"], use_model=False, judge=judge))
    f = final(ev)
    return f


def check_clean(text):
    for pat in FORBIDDEN:
        assert not re.search(pat, text, re.I), (pat, text)
    assert not re.search(r"\b\d+(?:\.\d+)?\s*%\s*(?:chance|likelihood|fault)", text, re.I)


# ------------------------------------------------------------------------------------------------ routing and fast path
@pytest.mark.parametrize("q,t", [("Explain Edge Neural AI", "explain"), ("How does the model detect abnormal sound?", "detect"), ("Why did the anomaly score increase?", "why_score"),
                                 ("Which acoustic frequencies changed?", "frequencies"), ("Is inference running on the ESP32 or the laptop?", "where"),
                                 ("Why is INT8 quantization used?", "int8"), ("Compare neural and conventional detection", "compare"),
                                 ("Explain the Edge AI system for a judge", "judge")])
def test_questions_route_to_the_right_topic(q, t):
    assert E.topic(q, "overview") == t
    f = ask(q, StubEdge(rows=rows_rising()))
    assert f["fast_path"] == f"edge_ai_{t}" and not f["fallback"] and f["validation"]["ok"]


@pytest.mark.parametrize("q", ["What is the motor temperature?", "Why is vibration increasing?", "Is the motor running?", "Why is the anomaly score elevated?"])
def test_other_questions_and_existing_pages_are_untouched(q):
    page = "diagnostics" if "anomaly" in q else "overview"
    assert E.topic(q, page) is None or q.startswith("Is the motor")                # an existing engine page keeps its own anomaly answer
    assert E.topic("Why is the anomaly score elevated?", "diagnostics") is None


def test_edge_page_makes_bare_anomaly_questions_edge_questions():
    assert E.topic("Why is the anomaly score elevated?", "edge") == "why_score"


# ------------------------------------------------------------------------------------------------ explain / detect
def test_explain_uses_artifact_facts_and_does_not_overclaim():
    f = ask("Explain Edge Neural AI", StubEdge())
    t = f["text"]
    assert "449 parameters" in t and "synthetic" in t.lower() and "[23, 8, 3, 8, 22]" in t
    assert "not a healthy result" in t and "artifact metadata ea-0.1.0" in t
    assert "Physically deployed: False" in t
    check_clean(t)


def test_detect_describes_the_method_from_the_schema():
    t = ask("How does the model detect abnormal sound?", StubEdge())["text"]
    assert "16000 Hz" in t and "1024-sample" in t and "22 features" in t and "consecutive windows" in t and "abstentions" in t
    assert "does not recognise named faults" in t
    check_clean(t)


# ------------------------------------------------------------------------------------------------ why did the score increase
def test_why_score_uses_live_score_history_and_bands_and_names_no_cause():
    stub = StubEdge(rows=rows_rising())
    t = ask("Why did the anomaly score increase?", stub)["text"]
    assert "2.60" in t and "ANOMALY" in t and "1800 RPM" in t and "`simulated_input`" in t
    assert "rose from a typical" in t and "first crossed 1.0" in t
    assert "band 9" in t and "+12.0 dB" in t                                        # the planted band deviation, from the healthy signature
    assert "cause cannot be determined" in t
    assert "not the ESP32" in t or "not the ESP32-S3" in t
    check_clean(t)
    assert set(stub.calls) <= {"overview", "history", "signal", "models"}


def test_why_score_with_flat_history_does_not_claim_an_increase():
    flat = [{"t": float(i), "score": 0.7, "state": "NORMAL", "state_code": 2, "threshold": None, "rpm": 1800.0, "quality": "OK"} for i in range(12)]
    t = ask("Why did the anomaly score increase?", StubEdge(rd=reading(score=0.7, state="NORMAL", code=2, bands=False), rows=flat))["text"]
    assert "do not see a clear increase" in t and "rose from" not in t
    assert "Per-band levels are not available" in t


def test_why_score_with_too_little_history_says_so():
    t = ask("Why did the anomaly score increase?", StubEdge(rows=rows_rising()[:3]))["text"]
    assert "too few" in t and "cause cannot be determined" in t


def test_abstaining_state_is_never_called_healthy():
    rd = reading(state="NOT_RUNNING", code=1, score=0.0, bands=False, quality="MOTOR_STOPPED")
    t = ask("Why did the anomaly score increase?", StubEdge(rd=rd, rows=rows_rising()))["text"]
    assert "abstaining" in t and "not a healthy result" in t
    assert not re.search(r"\b(?:is|means|indicates)\s+healthy\b", t)


def test_physical_why_score_has_no_invented_bands():
    rd = {"edge_ai_available": True, "edge_anomaly_score": 1.7, "edge_anomaly_state": "SUSPECT", "edge_state_code": 3, "edge_rpm": 1700.0, "edge_speed_bin": 2,
          "edge_input_quality": "OK", "edge_model_version": "ea-0.1.0", "edge_execution_source": "esp32s3", "edge_anomaly_threshold": 0.31}
    t = ask("Why did the anomaly score increase?", StubEdge(mode_src="esp32s3", rd=rd, rows=rows_rising()), mode="PHYSICAL")["text"]
    assert "only summaries" in t and "cannot say which bands or features moved" in t and "band 9" not in t
    check_clean(t)


# ------------------------------------------------------------------------------------------------ frequencies
def test_frequencies_simulation_reports_only_real_band_deviation_and_no_history_claim():
    t = ask("Which acoustic frequencies changed?", StubEdge())["text"]
    assert "SIMULATED" in t and "(band 9)" in t and "+12.0 dB" in t
    assert "cannot say how any band changed over time" in t and "not a measured spectrum" in t
    check_clean(t)


def test_frequencies_physical_uses_three_shares_and_dominant_frequency_only():
    sig = {"available": True, "origin": "PHYSICAL_SUMMARY", "summary": {"band_low_pct": 61.2, "band_mid_pct": 30.1, "band_high_pct": 8.7, "dominant_hz": 190.0, "spectral_centroid_hz": 842.0}}
    t = ask("Which acoustic frequencies changed?", StubEdge(mode_src="esp32s3", signal=sig), mode="PHYSICAL")["text"]
    assert "raw spectra do not leave the device" in t and "low 61.2%" in t and "mid 30.1%" in t and "high 8.7%" in t and "190 Hz" in t
    assert "cannot say which frequencies changed" in t and "band 9" not in t and "FFT" in t
    check_clean(t)


def test_frequencies_physical_without_a_summary_says_unavailable():
    t = ask("Which acoustic frequencies changed?", StubEdge(mode_src="esp32s3"), mode="PHYSICAL")["text"]
    assert "No fresh microphone summary" in t and "cannot report band shares" in t


# ------------------------------------------------------------------------------------------------ where does inference run
@pytest.mark.parametrize("src,phrase", [("simulated_input", "synthesised from simulator state"), ("host_python", "ran on the laptop"),
                                        ("host_firmware_c", "device-simulation mode")])
def test_where_host_sources_never_claim_the_esp32(src, phrase):
    t = ask("Is inference running on the ESP32 or the laptop?", StubEdge(mode_src=src, rd=reading(src, bands=False)))["text"]
    assert f"`{src}`" in t and phrase in t
    assert "No physical ESP32-S3 inference has been observed" in t
    assert not re.search(r"(?:is|was) (?:running|produced|executed|computed) on the esp32", t, re.I)
    assert not E.claims(t, src)


def test_where_esp32s3_is_stated_only_for_that_source():
    t = ask("Is inference running on the ESP32 or the laptop?", StubEdge(mode_src="esp32s3", rd=reading("esp32s3", bands=False, version="ea-0.1.0"), deployed=["ea-0.1.0"]), mode="PHYSICAL")["text"]
    assert "produced on the ESP32-S3" in t or "produced ON the physical ESP32-S3" in t
    assert "ea-0.1.0" in t and "No physical ESP32-S3 inference has been observed" not in t


# ------------------------------------------------------------------------------------------------ INT8
def test_int8_quotes_artifact_and_evaluation_numbers_exactly():
    meta, ev = R.load("ea-0.1.0").meta, R.evaluation("ea-0.1.0")
    t = ask("Why is INT8 quantization used?", StubEdge())["text"]
    a = meta["architecture"]
    assert f"{a['parameters']} parameters" in t and f"{a['fp32_bytes']} bytes" in t and f"{a['int8_artifact_bytes']} bytes" in t and "736" in t
    assert "no embedded inference library" in t and "deterministic" in t
    for split, v in ev.items():
        q = v["quantization"]
        assert f"{q['auroc_fp32']:.3f} -> {q['auroc_int8']:.3f}" in t
        assert f"{q['f1_fp32']:.3f} -> {q['f1_int8']:.3f}" in t
    assert "lowers detection slightly" in t and "synthetic data only" in t
    assert "NOT ESP32" not in t and "No ESP32-S3 timing has been measured" in t
    check_clean(t)


# ------------------------------------------------------------------------------------------------ compare
def test_compare_reports_the_evaluation_verbatim_and_the_honest_negative_result():
    ev = R.evaluation("ea-0.1.0")
    t = ask("Compare neural and conventional detection", StubEdge())["text"]
    n, s = ev["test_main"]["methods"]["neural_int8"]["overall"], ev["test_main"]["methods"]["statistical_acoustic"]["overall"]
    assert "did NOT beat the statistical acoustic baseline" in t
    assert f"AUROC {n['auroc']:.3f} vs {s['auroc']:.3f}" in t
    assert "test_main" in t and "test_shift" in t and "origin synthetic" in t
    assert f"{ev['test_main']['windows']} windows" in t
    ns, ss = ev["test_shift"]["methods"]["neural_int8"]["overall"], ev["test_shift"]["methods"]["statistical_acoustic"]["overall"]
    assert ns["auroc"] > ss["auroc"] and f"higher AUROC than the statistical acoustic baseline ({ns['auroc']:.3f} vs {ss['auroc']:.3f})" in t
    assert "Best F1 on `test_main`: `fusion_multisensor`" in t
    assert "synthetic" in t and "No physical data" in t
    check_clean(t)


def test_every_percent_or_decimal_figure_in_compare_comes_from_the_evaluation_file():
    ev = R.evaluation("ea-0.1.0")
    allowed = set()

    def walk(x):
        if isinstance(x, dict):
            [walk(v) for v in x.values()]
        elif isinstance(x, list):
            [walk(v) for v in x[:50]]
        elif isinstance(x, (int, float)):
            for nd in (3, 4):
                allowed.add(f"{x:.{nd}f}")
            allowed.add(str(x))
    walk(ev)
    t = ask("Compare neural and conventional detection", StubEdge())["text"]
    body = t.split("*Evidence")[0]
    for tok in re.findall(r"(?<![\w.`])\d+\.\d+(?![\w])", body):
        assert tok in allowed, f"figure {tok} is not in evaluation.json"


# ------------------------------------------------------------------------------------------------ judge
def test_judge_is_structured_and_states_what_is_not_verified():
    t = ask("Explain the Edge AI system for a judge", StubEdge())["text"]
    for h in ("**What is built**", "**What is verified in software**", "**What is NOT verified**", "**Safety**"):
        assert h in t
    assert "No inference has been observed on a physical ESP32-S3" in t and "not been flashed" in t and "No physical acoustic data" in t
    assert "did not beat the conventional statistical baseline" in t and "synthetic" in t
    check_clean(t)


def test_judge_flag_on_an_edge_page_uses_the_edge_explanation():
    f = ask("Explain this page", StubEdge(), page="edge", judge=True)
    assert f["fast_path"] == "edge_ai_judge" and "What is NOT verified" in f["text"]


# ------------------------------------------------------------------------------------------------ unavailable
@pytest.mark.parametrize("q", ["Why did the anomaly score increase?", "Which acoustic frequencies changed?", "Is inference running on the ESP32 or the laptop?"])
def test_unavailable_edge_ai_gives_an_honest_not_reporting_answer(q):
    for edge in (StubEdge(available=False, reason="no simulation is running"), None):
        t = ask(q, edge)["text"]
        assert "not reporting" in t.lower() and "not a healthy result" in t.lower() or "not reporting" in t.lower()
        assert not re.search(r"running on the esp32", t, re.I)
        check_clean(t)


def test_a_failing_edge_service_never_breaks_the_copilot():
    class Boom:
        def overview(self, mode):
            raise RuntimeError("boom")
    t = ask("Why did the anomaly score increase?", Boom())["text"]
    assert "not reporting" in t.lower()


# ------------------------------------------------------------------------------------------------ guards on model-written text
@pytest.mark.parametrize("text,src,expect", [
    ("The Edge AI anomaly score is a fault probability of 80%.", "simulated_input", True),
    ("The neural model gives a 90% chance of a fault.", "simulated_input", True),
    ("The Edge AI confirms a fault in the bearing.", "simulated_input", True),
    ("The neural inference runs on the ESP32 right now.", "simulated_input", True),
    ("The neural inference runs on the ESP32 right now.", "esp32s3", False),
    ("The neural inference does not run on the ESP32; it ran on the laptop.", "host_python", False),
    ("The Edge AI is NOT_RUNNING, which is healthy.", "simulated_input", True),
    ("The Edge AI reports NOT_RUNNING; abstaining means healthy sound.", "simulated_input", True),
    ("The score is not a probability and does not confirm a fault.", "simulated_input", False),
    ("The motor temperature is 58 C.", "simulated_input", False),
])
def test_claim_guard(text, src, expect):
    assert bool(E.claims(text, src)) is expect


def test_a_model_answer_with_a_forbidden_edge_claim_is_replaced_by_the_evidence_answer(tmp_path):
    class Fake:
        enabled = True
        busy = __import__("threading").Semaphore(1)
        model = "stub"

        def status(self, *a, **k):
            return {"available": True, "model": "stub"}

        def stream(self, msgs, **k):
            yield "The neural inference runs on the ESP32 and the anomaly probability is high."

    cp = C.Copilot(FakeDiag(), ROOT, client=Fake())
    cp.edge_provider = lambda: StubEdge()
    cp._cached_context = lambda *a, **k: ({"condition": {"state": "WARNING", "label": "x"}}, [])
    cp.docs.search = lambda *a, **k: []
    ev = list(cp.chat(mode="SIMULATION", page="evaluation", question="Summarise the evaluation status", include=["measurements"], use_model=True))
    f = final(ev)
    assert f["fallback"] and any("ESP32" in c or "probab" in c for c in f["validation"].get("unsupported_claims", []))


# ------------------------------------------------------------------------------------------------ no command path
def test_copilot_edge_module_imports_nothing_from_control_device_or_safety():
    src = Path(E.__file__).read_text(encoding="utf-8")
    assert not re.search(r"^\s*(from|import)\s+torqva\.(control|device|api\.device|safety)", src, re.M)
    assert not re.search(r"\b(?:send_command|set_rpm|set_pwm|start_motor|stop_motor|write_command|manual)\b", src)


def test_edge_answers_only_use_read_only_accessors_and_a_command_still_gets_the_advisory():
    stub = StubEdge(rows=rows_rising())
    for q in ("Explain Edge Neural AI", "Why did the anomaly score increase?", "Is inference running on the ESP32 or the laptop?", "Which acoustic frequencies changed?",
              "Explain the Edge AI system for a judge", "Compare neural and conventional detection", "Why is INT8 quantization used?"):
        ask(q, stub)
    assert set(stub.calls) <= StubEdge.ALLOWED                                     # any other attribute access raises AssertionError in the stub
    f = ask("Stop the motor and run the neural model on the ESP32", stub)
    assert f["fast_path"] == "command_advisory"


def test_a_stub_that_raises_on_any_write_accessor_is_never_triggered():
    stub = StubEdge()
    with pytest.raises(AssertionError):
        stub.start()                                                               # proves the stub would catch a command call
    ask("Explain Edge Neural AI", stub)


def test_real_edge_service_without_a_simulation_is_not_reporting():
    from torqva.edge_ai.service import EdgeAiService
    t = ask("Why did the anomaly score increase?", EdgeAiService(None))["text"]
    assert "not reporting" in t.lower()
    t2 = ask("Explain Edge Neural AI", EdgeAiService(None))["text"]
    assert "449 parameters" in t2 and "not reporting" in t2.lower()


def test_final_event_carries_the_edge_provenance():
    f = ask("Is inference running on the ESP32 or the laptop?", StubEdge(rd=reading(bands=False)))
    assert f["edge_ai"] == {"topic": "where", "execution_source": "simulated_input"}
    json.dumps(f, default=str)
