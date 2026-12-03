"""Software verification evidence for the firmware-integrated model, written to artifacts/<version>/verification.json.

    python -m torqva.edge_ai.verify            # parity numbers (needs: cd firmware && pio run -e edge_host)
    python -m torqva.edge_ai.verify --build    # also compile the ESP32-S3 production and Edge AI profiles and record their static memory

Everything recorded here is host measurement or compiler/linker output. None of it is ESP32-S3 runtime behaviour: no board was connected, flashed or
timed. The `not_measured` list says what only a physical bench can provide.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import time
from pathlib import Path

import numpy as np

from . import dataset as D
from . import model as M
from . import parity as P
from . import registry as R
from . import schema as S
from . import synth

FW = D.ROOT / "firmware"
NOT_MEASURED = ["inference latency on the ESP32-S3", "feature extraction time on the ESP32-S3", "runtime heap, internal RAM and PSRAM use", "task stack high-water mark",
                "worst-case processing time under load", "dropped audio windows on hardware", "offline inference with Wi-Fi/USB/backend disconnected",
                "microphone-to-score behaviour with real sound", "detection accuracy on the physical motor"]


def _parity(version: str) -> dict:
    art = R.load(version)
    words, rpm = [], []
    for k, sev in (("healthy", 0.0), ("imbalance", 0.75), ("bearing", 1.0), ("looseness", 1.0), ("electrical", 0.5), ("ambient_noise", 0.0), ("clipping", 0.0), ("mic_dropout", 0.0)):
        s = synth.make_session(5151, k, sev, n_windows=40, shift=(k == "healthy"))
        words.append(s.words)
        rpm.append(s.rpm)
    words, rpm = np.concatenate(words), np.concatenate(rpm)
    feat = P.feature_parity(words, rpm)
    te = D.build_table("test_main")
    u = te.usable()
    x = M.model_inputs(te.feats[u][::5][:3000], te.rpm[u][::5][:3000], art.norm)
    model = P.model_parity(art, x)
    idx = np.r_[0:2500, 19000:22000]
    idx = idx[idx < len(te)]
    st = P.state_parity(art, te.feats[idx], te.quality[idx], te.rpm[idx])
    return {"features": {"windows": feat["windows"], "max_abs_overall": feat["max_abs_overall"], "max_rel_overall": feat["max_rel_overall"],
                         "quality_agreement": feat["quality_agreement"], "per_feature": feat["per_feature"],
                         "reference_precision": "float64 (numpy)", "firmware_precision": "float32"},
            "model": model, "model_identity": P.hash_parity(art), "state_machine": st}


def _build(env: str) -> dict:
    t = time.time()
    p = subprocess.run(["pio", "run", "-e", env], cwd=str(FW), capture_output=True, text=True, timeout=1800)
    out = p.stdout + p.stderr
    ram = re.search(r"RAM:\s+\[.*?\]\s+([\d.]+)%\s+\(used (\d+) bytes from (\d+) bytes\)", out)
    fl = re.search(r"Flash:\s+\[.*?\]\s+([\d.]+)%\s+\(used (\d+) bytes from (\d+) bytes\)", out)
    return {"env": env, "success": p.returncode == 0 and "[SUCCESS]" in out, "seconds": round(time.time() - t, 1),
            "static_ram_bytes": int(ram.group(2)) if ram else None, "static_ram_total": int(ram.group(3)) if ram else None,
            "flash_bytes": int(fl.group(2)) if fl else None, "flash_total": int(fl.group(3)) if fl else None}


def _waveform() -> dict:
    r = P.waveform_parity()
    tol = lambda n: P.BAND_TOLERANCE_DB if n.startswith("band") else P.FEATURE_TOLERANCE_ABS[n]
    return {"windows": r["windows"], "compared": r["compared"], "classes": r["classes"], "quality_mismatches": len(r["quality_mismatches"]),
            "wrong_length_rejected": P.wrong_length_is_rejected(),
            "per_feature": {n: {"measured_max_abs": w["max_abs"], "asserted_tolerance": tol(n), "worst_case_waveform": w["at"]} for n, w in r["per_feature"].items()},
            "arithmetic": "firmware code built with strict single-precision SSE and no fused multiply-add on the host; the ESP32-S3 FPU has a fused MADD.S that the host cannot reproduce"}


def _reproducibility(version: str) -> dict:
    from . import workflow as W
    a, b = W.reproduce(version), W.reproduce(version)
    return {"retrained_twice_from_the_recorded_seed": True, "onnx_bytes_identical_to_registered": a["onnx_sha256_equal"], "header_identical_to_registered": a["header_sha256_equal"],
            "compiled_model_hash_identical_to_registered": a["compiled_model_hash_equal"],
            "int8_weights_identical": a["int8_weights_equal"], "normalizer_identical": a["norm_equal"], "thresholds_identical": a["thresholds_equal"],
            "checkpoint_state_sha256": a["state_sha256"], "two_runs_agree": a["state_sha256"] == b["state_sha256"] and a["onnx_sha256"] == b["onnx_sha256"]}


def _schema(version: str) -> dict:
    import re
    from . import registry as R
    art = R.load(version)
    hdr = (D.ROOT / "firmware" / "lib" / "torqva_core" / "edge_ai" / "edge_model_data.h").read_text(encoding="utf-8")
    return {"feature_version": S.FEATURE_VERSION, "fingerprint": S.schema_fingerprint(), "artifact_fingerprint": art.meta.get("schema_fingerprint"),
            "header_feature_version": re.search(r'kFeatureVersion\[\] = "([^"]+)"', hdr).group(1), "enforced_by": "registry.load refuses an artifact whose fingerprint differs"}


def _workflow(esp32: bool) -> dict:
    import tempfile
    from . import workflow as W
    with tempfile.TemporaryDirectory(prefix="edge_wf_") as d:
        root = Path(d)
        ids = W.make_fixture_captures(root)
        r = W.run(root, allow_fixture=True, esp32=esp32)
        return {"fixture_sessions": len(ids), "stages": [{k: v for k, v in s.items() if k != "note"} for s in r["stages"]], "deployable": r["meta"]["deployable"],
                "categories": next(s for s in r["stages"] if s["stage"] == "qualification")["categories"],
                "note": "isolated synthetic fixtures; none promoted; written only to a temporary directory; the registered artifact and firmware header were not touched"}


def run(version: str = "ea-0.1.0", build: bool = False) -> dict:
    v = {"version": version, "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "kind": "software verification (host + compiler); no hardware involved",
         "parity_python_vs_firmware_c": _parity(version) if P.available() else {"available": False, "reason": "edge_host harness not built (cd firmware && pio run -e edge_host)"},
         "waveform_parity": _waveform() if P.available() else {"available": False},
         "reproducibility": _reproducibility(version), "schema": _schema(version), "not_measured": NOT_MEASURED}
    out = D.ARTIFACT_DIR / version / "verification.json"
    prev = json.loads(out.read_text(encoding="utf-8")) if out.exists() else {}
    v["workflow_on_fixtures"] = _workflow(esp32=build) if (build or "workflow_on_fixtures" not in prev) else prev["workflow_on_fixtures"]
    if build:
        base, edge, wl = _build("esp32s3"), _build("esp32s3_edge_ai"), _build("esp32s3_wireless_edge_ai")
        v["firmware_builds"] = {"baseline": base, "edge_ai": edge, "wireless_edge_ai": wl}
        if base["success"] and edge["success"]:
            v["firmware_builds"]["added_static_ram_bytes"] = edge["static_ram_bytes"] - base["static_ram_bytes"]
            v["firmware_builds"]["added_flash_bytes"] = edge["flash_bytes"] - base["flash_bytes"]
            v["firmware_builds"]["note"] = "linker figures at compile time; not runtime heap, stack or PSRAM measurements"
    elif "firmware_builds" in prev:
        v["firmware_builds"] = prev["firmware_builds"]                       # keep the last recorded build figures when only parity is refreshed
    out.write_text(json.dumps(v, indent=1), encoding="utf-8")
    return v


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--build", action="store_true")
    ap.add_argument("--version", default="ea-0.1.0")
    a = ap.parse_args()
    r = run(a.version, a.build)
    pf = r["parity_python_vs_firmware_c"]
    print(json.dumps({"parity": {k: v for k, v in pf.items() if k in ("model", "state_machine")}, "builds": r.get("firmware_builds")}, indent=1)[:2500])
