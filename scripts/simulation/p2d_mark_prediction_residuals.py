"""Mark the PHYSICAL forecast residual statistics as unreliable (Phase 2 approval).

A bench probe wrote into the physical prediction store on 21 Dec 2026. Its forecasts were removed by p2c_repair_learning_state.py, but the residual series keep plain numbers with no
origin, so the values it may have added cannot be separated. This adds one `residual_provenance` record to the PHYSICAL block; it changes and deletes nothing else. The prediction
engine then reports those series as unreliable until every stored value has been replaced by a new residual.

Dry run by default. Stop the backend first: it rewrites the same file. Usage: python p2d_mark_prediction_residuals.py [--store FILE] [--log-dir DIR] [--apply]
"""
import argparse
import copy
import hashlib
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
REASON = ("A bench probe wrote fixture data into this store on 2026-12-21. Residuals carry no origin, so values it may have added cannot be separated from real ones. "
          "See docs/reports/ai-intelligence-v2/CLOSURE_REPORT.md section 2.")


def mark(data: dict, now: float) -> bool:
    p = data["modes"]["PHYSICAL"]
    if p.get("residual_provenance") or not any((p.get("residuals_by_target") or {}).values()):
        return False
    p["residual_provenance"] = {"status": "UNRELIABLE", "reason": REASON, "marked_at": now, "replaced": {}}
    return True


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--store", default=str(ROOT / "backend" / "data" / "prediction_history.json"))
    ap.add_argument("--log-dir", default=str(ROOT.parent / "Torqva-backups" / "ai-intelligence-v2" / ("residual-mark-" + time.strftime("%Y%m%d-%H%M%S"))))
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    store = Path(a.store)
    raw = store.read_bytes()
    before = json.loads(raw)
    after = copy.deepcopy(before)
    if not mark(after, time.time()):
        print("nothing to mark (already marked, or no residuals)")
        return 0
    rest = copy.deepcopy(after)
    rest["modes"]["PHYSICAL"].pop("residual_provenance")
    if rest != before:
        raise SystemExit("refused: something other than the marker would change")
    print("would add residual_provenance to PHYSICAL; every other value is identical")
    if not a.apply:
        print("dry run: nothing written (use --apply)")
        return 0
    from torqva.intelligence.snapshots import write_json_atomic
    log = Path(a.log_dir)
    log.mkdir(parents=True, exist_ok=False)
    (log / store.name).write_bytes(raw)
    if not write_json_atomic(store, after, prefix="prediction_history."):
        raise SystemExit("write failed; the store is unchanged")
    sha = lambda b: hashlib.sha256(b).hexdigest()
    (log / "mark_log.json").write_text(json.dumps({"store": str(store), "sha256_before": sha(raw), "sha256_after": sha(store.read_bytes()), "added": after["modes"]["PHYSICAL"]["residual_provenance"]}, indent=1), encoding="utf-8")
    print("marked; log and original:", log)
    return 0


if __name__ == "__main__":
    sys.exit(main())
