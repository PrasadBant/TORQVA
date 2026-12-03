"""'Explain for a Judge': a plain-language explanation of a TORQVA module for a demonstration, an academic evaluation or a first-time reader.

The wording of each module is limited to what the engines' own outputs and documented rules state (see the page rules in copilot.SYSTEM); it makes no
claim about accuracy, certification or physical validation. The deterministic block is shown with or without a language model; the model, when used,
is asked to follow the same structure using only the supplied evidence.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

MODULES: Dict[str, Dict[str, str]] = {
    "live": {"name": "Live Monitor", "does": "Shows the motor's measured speed, current, voltage, temperature, vibration and sound as they arrive, each labelled measured, derived, simulated, stale or unavailable.",
             "principle": "Direct sensor readings and simple derived quantities (for example electrical input power = voltage x current).", "algo": "No interpretation: values are shown with their source and age."},
    "overview": {"name": "Overview", "does": "Summarises the motor's current condition, what is known, what is missing and what to look at next.",
                 "principle": "A condition label built from the specialist engines' states and the quality of the available data.", "algo": "Combines the engines' outputs; it adds no new analysis of its own."},
    "diagnostics": {"name": "Anomaly Detection", "does": "Flags when the motor's behaviour departs from what is normal for the current operating point and says which measurements contribute most.",
                    "principle": "Statistical deviation from a reference: per-signal z-scores and a multivariate distance (Mahalanobis) over several signals together.",
                    "algo": "It compares live readings with a stored reference, scores the deviation, and ranks each signal's share of it."},
    "predictions": {"name": "Failure Prediction", "does": "Forecasts where selected signals are heading over a short horizon, with an uncertainty band, and warns if a limit might be crossed.",
                    "principle": "Trend extrapolation with uncertainty intervals and threshold-proximity checks.", "algo": "It extends recent behaviour forward, reports a central path with lower and upper bounds, and states whether the uncertainty is calibrated. Remaining useful life is not claimed."},
    "interventions": {"name": "Action Recommendations", "does": "Ranks possible corrective actions and explains why, with supporting and missing evidence.",
                      "principle": "Rule- and evidence-based ranking with what-if estimates of expected benefit.", "algo": "Candidate actions are scored against the current evidence. Estimated benefits are predictions, not verified results, and nothing is executed."},
    "tests": {"name": "Diagnostic Investigation", "does": "Compares competing explanations for an observed problem and shows the evidence for and against each.",
              "principle": "Hypothesis testing: each hypothesis has a support score, contradicting evidence and missing evidence.", "algo": "Evidence is matched to hypotheses and ranked; the result is a leading hypothesis with its limits, not a confirmed root cause."},
    "recovery": {"name": "Recovery Verification", "does": "Checks whether the motor's readings returned toward a healthy reference after an intervention.",
                 "principle": "Before/after comparison against a healthy reference, with a comparability check.", "algo": "It compares pre- and post-intervention data under matching conditions and gives a verdict; improved readings are not the same as a physical repair."},
    "learning": {"name": "Continuous Intelligence", "does": "Decides which recorded evidence is trustworthy enough to learn from and keeps track of the reference models built from it.",
                 "principle": "Evidence qualification and validated reference models.", "algo": "Qualified recordings update candidate models, which are validated before use. Nothing changes motor protection, and a model is not activated automatically."},
    "evaluation": {"name": "Performance Evaluation", "does": "Measures how well TORQVA's analysis performs on defined test cases and reports the scope of each result.",
                   "principle": "Benchmarking against baselines with sample counts.", "algo": "Metrics are reported with how many cases they cover and whether the data was synthetic or physical; synthetic results are not physical accuracy."},
    "workflow": {"name": "Diagnostic Workflow", "does": "Collects the findings of the other modules for an incident and tracks it from detection to review.", "principle": "An incident record that links evidence over time.",
                 "algo": "It organises existing evidence; it makes no additional judgement."},
    "scenario": {"name": "Scenario Studio", "does": "Lets you define and run simulated motor scenarios (for example an injected fault) and watch the analysis respond.", "principle": "Controlled simulation of motor behaviour.",
                 "algo": "The simulator generates data for the chosen scenario; every result is SIMULATED and never physical evidence."},
    "lab": {"name": "Scenario Lab", "does": "Runs and compares simulated experiments so the analysis can be exercised without hardware.", "principle": "Repeatable simulated experiments.",
            "algo": "Experiments run in the simulator; their results demonstrate the method and are not physical validation."},
    "twin": {"name": "Digital Twin", "does": "A 3D view of the motor assembly showing its status from real data only.", "principle": "Visualisation of reported state.", "algo": "It displays values; it does not simulate or predict."},
    "device": {"name": "Hardware Manager", "does": "Shows the connection to the ESP32 and its readiness.", "principle": "Authenticated device link status.", "algo": "Status display only."},
    "firmware": {"name": "Firmware Manager", "does": "Shows firmware status and update state.", "principle": "Device-reported firmware information.", "algo": "Status display only."},
}
JUDGE_PROMPT = ("\nEXPLAIN FOR A JUDGE: the reader is a first-time evaluator. Use plain language and short sentences. Structure: **What this module does**, **Why it matters**, "
                "**Engineering principle**, **Evidence in this run** (values from the CONTEXT with their source labels), **How the result is produced**, **Limitations** and "
                "**Status of this result** (say plainly whether it is measured, simulated, predicted or unverified). Never overstate: no accuracy percentage, no 'validated' or 'certified' "
                "unless the CONTEXT says so. Keep it under 260 words.")


def explanation(page: str, mode: str, ctx: Optional[Dict[str, Any]] = None) -> str:
    """The model-free part: what the module is, how it works, and the status of the evidence, written for a first-time reader."""
    m = MODULES.get(page) or {"name": page or "this page", "does": "Presents part of the TORQVA analysis.", "principle": "See the page.", "algo": "See the page."}
    sim = mode.upper() == "SIMULATION"
    cond = ((ctx or {}).get("condition") or {}).get("label")
    status = ("SIMULATED: the values come from the simulator, so this demonstrates the method but is not physical validation." if sim else
              "PHYSICAL mode: values are real readings only while the device is connected and fresh; otherwise they are marked unavailable or stale, and nothing is substituted.")
    return "\n".join([
        f"**What this module does** ({m['name']})", m["does"], "",
        "**Engineering principle**", m["principle"], "",
        "**How the result is produced**", m["algo"], "",
        "**Status of this result**", status + (f" Current condition: {cond}." if cond else ""), "",
        "**Limitations**", "TORQVA's detection and prediction have not been validated against real motor faults; results are decision support, not a certified diagnosis, and the Copilot cannot operate the motor.",
    ])
