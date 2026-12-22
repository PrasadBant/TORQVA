"""Model artifact registry: loads versioned Edge AI artifacts from artifacts/<version>/ and reports their lifecycle status truthfully.

Lifecycle labels never overstate: an artifact is `synthetic_prototype` until a model is trained on verified physical data, and
`physically_deployed` is only ever true when a real device reports that model version over the authenticated link (see service.py).
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np

from . import schema as S
from .dataset import ARTIFACT_DIR, Normalizer
from .model import Int8Layer, Int8Model

LIFECYCLE = ("development_prototype", "synthetic_trained", "validated", "exported_artifact", "firmware_integrated", "physically_deployed")


@dataclass
class Artifact:
    version: str
    path: Path
    meta: dict
    norm: Normalizer
    int8: Int8Model
    thresholds: List[float]

    def summary(self, deployed_versions: Optional[List[str]] = None) -> dict:
        m = self.meta
        deployed = bool(deployed_versions and self.version in deployed_versions)
        return {
            "version": self.version, "feature_version": m["feature_version"], "stage": m["stage"], "architecture": m["architecture"],
            "dataset_origin": m["dataset"]["provenance"]["origin"], "status": {**m["status"], "physically_deployed": deployed},
            "lifecycle": lifecycle(m, deployed), "thresholds": m["thresholds"], "int8_artifact_bytes": m["architecture"]["int8_artifact_bytes"],
            "artifact_hashes": m.get("artifacts", {}), "host_timing_ms_per_window": m["host_timing_ms_per_window"],
        }


def lifecycle(meta: dict, deployed: bool) -> List[dict]:
    st = meta["status"]
    trained_on = str(st.get("trained_on", "")).lower()
    phys_val = (st.get("validated") == "physical_independent_evaluation") or bool(st.get("physically_calibrated"))
    done = {"development_prototype": True, "synthetic_trained": "synthetic" in trained_on, "validated": phys_val,
            "exported_artifact": True, "firmware_integrated": bool(st.get("firmware_integrated")), "physically_deployed": deployed}
    note = {"development_prototype": "software-only prototype",
            "synthetic_trained": "trained on synthetic sessions only" if done["synthetic_trained"] else "trained on qualified physical captures",
            "validated": "independent evaluation exists on physical validation data" if phys_val else "independent evaluation exists on SYNTHETIC data only; no physical validation",
            "exported_artifact": "FP32 ONNX, INT8 parameters and the firmware header are generated",
            "firmware_integrated": "source compiles for the ESP32-S3 target and passes host parity tests; not flashed",
            "physically_deployed": "model version verified on a connected ESP32-S3" if deployed else "requires a real device to report this model version; none has"}
    return [{"stage": k, "reached": bool(done[k]), "note": note[k]} for k in LIFECYCLE]


def versions() -> List[str]:
    if not ARTIFACT_DIR.exists():
        return []
    return sorted(p.name for p in ARTIFACT_DIR.iterdir() if p.is_dir() and (p / "metadata.json").exists())


def load(version: Optional[str] = None) -> Artifact:
    vs = versions()
    if not vs:
        raise FileNotFoundError("no Edge AI artifact has been generated (python -m torqva.edge_ai.pipeline)")
    version = version or vs[-1]
    path = ARTIFACT_DIR / version
    meta = json.loads((path / "metadata.json").read_text(encoding="utf-8"))
    z = np.load(path / "int8_model.npz")
    scales = z["scales"]
    layers = [Int8Layer(z[f"w{i}"], z[f"b{i}"], z[f"m{i}"], float(scales[i][0]), float(scales[i][1])) for i in range(len(scales))]
    if meta["feature_version"] != S.FEATURE_VERSION:
        raise ValueError(f"artifact feature schema {meta['feature_version']} does not match {S.FEATURE_VERSION}")
    fp = meta.get("schema_fingerprint")                       # stamped by verify.stamp_schema / the workflow: band edges, order, rates, regimes and clip levels must all agree
    if fp and fp != S.schema_fingerprint():
        raise ValueError(f"artifact {version} was built for a different feature schema (fingerprint {fp[:12]} != {S.schema_fingerprint()[:12]})")
    return Artifact(version, path, meta, Normalizer.from_json(meta["normalizer"]), Int8Model(layers), list(meta["thresholds"]["int8"]))


_status_cache: Dict[str, tuple] = {}


def validation_status(version: str) -> Dict[str, Any]:
    """The `status` block of a loadable artifact. Pages ask for it several times a second, so the (validated) load is repeated only when a file changed."""
    path = ARTIFACT_DIR / version
    stamp = tuple((f.stat().st_mtime_ns, f.stat().st_size) for f in (path / "metadata.json", path / "int8_model.npz"))
    hit = _status_cache.get(str(path))
    if hit is None or hit[0] != stamp:
        hit = _status_cache[str(path)] = (stamp, dict((load(version).meta or {}).get("status") or {}))
    return hit[1]


def evaluation(version: Optional[str] = None) -> Dict[str, dict]:
    version = version or versions()[-1]
    return json.loads((ARTIFACT_DIR / version / "evaluation.json").read_text(encoding="utf-8"))
