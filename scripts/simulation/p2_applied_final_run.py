"""The ONE final run of the applied benchmarks (investigation, recovery) on SIMULATED episodes.

    cd scripts/simulation ; $env:PYTHONUTF8=1
    python p2_applied_final_run.py --out <results.json> --purpose "final run" [--dry-run] [--dry-stride N]

Pre-registration: docs/reports/ai-intelligence-v2/selection/applied/ holds one JSON file per responsibility (schema torqva.p2.selection/1, with
"responsibility") and a SHA256SUMS file. The run refuses to start (nothing guarded is opened) when a selection file differs from its recorded hash, an
artifact differs, a manifest differs from its sidecar, the output file exists, or (real run) the access log already records the guarded role as opened.

Real run: the frozen-test episode manifests of each benchmark are opened ONCE; each opening is appended to ACCESS_LOG.jsonl (the harness record format,
sim_evaluation._record_access). --dry-run does the same on the DEV episodes (every --dry-stride-th episode), writes no access-log line, and says so in
the results. The real run is NOT performed unless --dry-run is absent. Selections are read-only here: nothing is re-selected on the frozen test episodes.
"""
import argparse
import hashlib
import json
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import p2_applied_common as C  # noqa: E402,I001
import p2_applied_investigation as INV  # noqa: E402,I001
import p2_applied_recovery as REC  # noqa: E402,I001

from torqva.analysis import sim_evaluation as se  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
SEL_DIR = REPO / "docs" / "reports" / "ai-intelligence-v2" / "selection" / "applied"
SCHEMA = "torqva.p2.selection/1"
RESPONSIBILITIES = ("investigation", "recovery")


class PreflightError(RuntimeError):
    pass


def sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for ch in iter(lambda: f.read(1 << 20), b""):
            h.update(ch)
    return h.hexdigest()


def sha_lf(p: Path) -> str:
    """SHA256 of the file with CRLF read as LF: the sidecars record the digest of the text that was written, and Windows wrote it with CRLF."""
    return hashlib.sha256(p.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def preflight(sel_dir: Path, role: str, out: Path, dry: bool, log: Path) -> dict:
    if out.exists():
        raise PreflightError(f"output {out} exists")
    sums = {}
    for ln in (sel_dir / "SHA256SUMS").read_text(encoding="utf-8").splitlines():
        if ln.strip():
            h, n = ln.split(None, 1); sums[n.lstrip("*").strip()] = h
    sels = {}
    for r in RESPONSIBILITIES:
        p = sel_dir / f"{r}.json"
        if p.name not in sums or sha(p) != sums[p.name]:
            raise PreflightError(f"{p.name}: missing from or different from SHA256SUMS")
        s = json.loads(p.read_text(encoding="utf-8"))
        if s.get("schema") != SCHEMA or s.get("responsibility") != r:
            raise PreflightError(f"{p.name}: not a {SCHEMA} selection for {r}")
        for a in s.get("artifacts", []):
            ap = Path(a["path"]) if Path(a["path"]).is_absolute() else REPO / a["path"]
            if not ap.is_file() or sha(ap) != a["sha256"]:
                raise PreflightError(f"{p.name}: artifact {a['path']} missing or changed")
        sels[r] = s
    mans = {}
    for r in RESPONSIBILITIES:
        d = C.ROOT / (REC.SET if r == "recovery" else r) / role
        m = d / "manifest.json"
        if sha_lf(m) != (d / "manifest.sha256").read_text().split()[0]:
            raise PreflightError(f"{r}/{role} manifest differs from its sidecar")
        mans[r] = m
    if not dry:
        opened = [x for x in se.read_access_log(log) if x.get("role") == role]
        if opened:
            raise PreflightError(f"the access log already records {role} as opened ({len(opened)} lines): a guarded role is opened once")
    return {"selections": sels, "manifests": {r: str(m) for r, m in mans.items()}}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True); ap.add_argument("--purpose", default="")
    ap.add_argument("--dry-run", action="store_true"); ap.add_argument("--dry-stride", type=int, default=16)
    ap.add_argument("--selection-dir", default=str(SEL_DIR)); ap.add_argument("--access-log", default=str(C.ROOT / "ACCESS_LOG.jsonl"))
    a = ap.parse_args()
    dry = a.dry_run
    role = "dev" if dry else "test"
    out, log = Path(a.out), Path(a.access_log)
    pre = preflight(Path(a.selection_dir), role, out, dry, log)
    sel_inv, sel_rec = pre["selections"]["investigation"], pre["selections"]["recovery"]
    t0 = time.time()
    result = {"label": "SIMULATION PERFORMANCE - not physical validation", "role_scored": role, "dry_run": dry,
              "note": ("dry run: DEV episodes stand in for the guarded role; no guarded file was opened, no access-log line was written" if dry else "final run: frozen-test episodes opened once"),
              "purpose": a.purpose or ("dry run" if dry else ""), "selections": {r: {"candidate_id": s["candidate_id"], "sha256": sha(Path(a.selection_dir) / f"{r}.json")} for r, s in pre["selections"].items()}}
    # ---- investigation -------------------------------------------------------------------------------------------------------------------
    im = json.loads(Path(pre["manifests"]["investigation"]).read_text(encoding="utf-8"))
    rm = json.loads(Path(pre["manifests"]["recovery"]).read_text(encoding="utf-8"))
    if not dry:
        for r, m in (("investigation", im), ("recovery", rm)):
            se._record_access(log, "test", f"torqva-ai-applied/{r}", f"applied-{r}", len(m["episodes"]), sel_inv["candidate_id"] if r == "investigation" else sel_rec["candidate_id"], a.purpose, False)
    ieps = im["episodes"][:: (a.dry_stride if dry else 1)]
    det, tt, hm, _dm, info = C.models()
    arms = [("baseline", sel_inv["baseline"]["dm"], sel_inv["baseline"]["policy"]), ("candidate", sel_inv["construct"]["dm"], sel_inv["construct"]["policy"])]
    inv_out = {}
    for arm, dmname, pol in arms:
        if arm == "candidate" and (dmname, pol) == (arms[0][1], arms[0][2]):        # the selection kept the shipped policy: one measurement, reported for both arms
            inv_out[arm] = {**inv_out["baseline"], "same_as_baseline": True}
            continue
        dm = C.dm_variant(dmname)
        res = [INV.run_episode(ep, det, tt, hm, dm, [pol], 7) for ep in ieps]
        inv_out[arm] = {"dm": dmname, "policy": pol, "score": INV.score({"episodes": ieps}, res)[pol], "n_episodes": len(ieps)}
    result["investigation"] = inv_out
    # ---- recovery (the selection is the unchanged engines: both are scored) ------------------------------------------------------------------
    reps = rm["episodes"][:: (a.dry_stride if dry else 1)]
    result["recovery"] = {"n_episodes": len(reps), "variants": {}}
    for var in ("shipped", sel_rec["construct"]["page6_criteria_variant"]):                # C5 is unchanged in both; the Page 6 arm differs
        if var in result["recovery"]["variants"]:
            continue
        REC.VARIANT = var
        rres = [REC.run_episode(ep, Path(tempfile.mkdtemp(prefix="p2rec-"))) for ep in reps]
        result["recovery"]["variants"][var] = REC.score({"episodes": reps}, rres)
    result["wall_s"] = round(time.time() - t0, 1)
    result["access_log_lines"] = None if dry else se.read_access_log(log)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=1, default=float), encoding="utf-8")
    print("wrote", out, "dry" if dry else "FINAL", result["wall_s"], "s")


if __name__ == "__main__":
    main()
