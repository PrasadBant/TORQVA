"""HOST timing and size of the Edge AI int8 models (NOT the ESP32-S3). Reads artifacts only; opens no port, writes nothing but stdout."""
import json
import time

import numpy as np

from torqva.edge_ai import registry
from torqva.edge_ai import schema as S

if __name__ == "__main__":
    out = {}
    for v in ("ea-0.1.0", "ea-sim-0.1.0"):
        a = registry.load(v)
        rng = np.random.RandomState(0)
        x = rng.randn(1, a.int8.layers[0].w.shape[1]).astype(np.float32)
        for _ in range(200):
            a.int8.scores(x)
        t = []
        for _ in range(3000):
            t0 = time.perf_counter(); a.int8.scores(x); t.append((time.perf_counter() - t0) * 1e3)
        m = a.meta
        out[v] = {"int8_param_bytes": a.int8.nbytes(), "int8_artifact_bytes_meta": m["architecture"]["int8_artifact_bytes"], "architecture": m["architecture"].get("layers") or m["architecture"],
                  "host_ms_per_window_median": round(float(np.median(t)), 4), "host_ms_per_window_p95": round(float(np.percentile(t, 95)), 4), "n": len(t), "label": "HOST (numpy int8 reference, this laptop), NOT ESP32-S3",
                  "recorded_in_metadata": m["host_timing_ms_per_window"], "ort_int8_crosscheck": m["ort_int8_crosscheck"], "status": m["status"], "integrity_notes": m["integrity_notes"]}
    print(json.dumps(out, indent=1, default=str)[:9000])
