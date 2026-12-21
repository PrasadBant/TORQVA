"""Generate named Phase 2 datasets (SIMULATED data only) into a directory outside the repository, one at a time, with a log line per dataset.

    cd backend ; $env:PYTHONUTF8=1 ; python ../scripts/simulation/p2_generate.py --names RC_300_a RC_30_a --out <dir>
    python ../scripts/simulation/p2_generate.py --suite-train 600 --out <suite dir>        # the five roles of suite v1 (see p2_specs.suite_specs)

Existing datasets (same spec, same engine) are skipped, never overwritten.
"""
import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import p2_common as C  # noqa: E402,I001
import p2_specs as S   # noqa: E402

from torqva.simulation import datasets as ds  # noqa: E402


def gen(name: str, spec: dict, out: Path) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    sp = ds.DatasetSpec.from_dict(spec)
    t = time.time()
    try:
        man = ds.generate_dataset(sp, out, progress=None)
    except FileExistsError:
        did = [d for d in out.iterdir() if d.is_dir() and (d / "manifest.json").is_file() and json.loads((d / "manifest.json").read_text(encoding="utf-8"))["spec_hash"] == sp.spec_hash()]
        man = json.loads((did[0] / "manifest.json").read_text(encoding="utf-8"))
        print(f"{name}: exists {man['dataset_id']}", flush=True)
        return man
    print(f"{name}: {man['dataset_id']} hash {man['content_hash'][:16]} rows {man['quality']['telemetry_rows']} missing {man['quality']['missing_windows']} "
          f"invalid {man['quality']['invalid_rows']} {round(time.time() - t, 1)} s", flush=True)
    return man


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--names", nargs="*", default=[])
    ap.add_argument("--suite-train", type=int)
    ap.add_argument("--suite-roles", nargs="*", default=["train", "val", "cal", "test", "ood_motor", "ood_operating", "ood_faults", "ood"])
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    out = Path(a.out)
    for n in a.names:
        spec = S.RC.get(n) or (S.PILOT if n == "PILOT" else None)
        if spec is None:
            raise SystemExit(f"unknown name {n}")
        gen(n, spec, out / n)
    if a.suite_train:
        for role, spec in S.suite_specs(a.suite_train).items():
            if role in a.suite_roles:
                gen(role, spec, out / role)


if __name__ == "__main__":
    main()
