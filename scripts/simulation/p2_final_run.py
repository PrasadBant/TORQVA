"""The ONE final run of benchmark suite v1 (SIMULATED data only): every pre-registered candidate and the existing models, scored on test and on each OOD role,
each guarded role opened exactly once, in a single invocation.

    cd backend ; $env:PYTHONUTF8=1
    python ../scripts/simulation/p2_final_run.py --suite <suite dir>/suite_manifest.json --out <results.json> --purpose "final run" [--dry-run]

Pre-registration. docs/reports/ai-intelligence-v2/selection/ holds one JSON file per candidate (schema torqva.p2.selection/1) and a `SHA256SUMS` file
(sha256sum format) that records the SHA256 of every selection file. A selection file names:
    candidate_id    unique id (the harness candidate name)
    factory         "package.module:callable"  OR  factory_file (path relative to the repository root) + factory ("callable")
                    callable(selection: dict) -> sim_evaluation.Candidate. The dict carries `_artifacts` {path as written: resolved absolute path}.
    factory_kwargs  free JSON passed through in the selection dict
    artifacts       [{"path": ..., "sha256": ...}] files the candidate needs (weights, hyper-parameters, factory file); path relative to the repository root or absolute
    selected_on     "val"   (and optionally "calibrated_on": "cal"): informational, the run fits / selects / calibrates on train / val / cal only
The run refuses to start (nothing is opened) when: a selection file differs from its recorded SHA256, an artifact differs, a candidate does not declare its
feature columns, a candidate reads a forbidden model input, candidate names collide, the output file exists, or (real run) the access log already shows a
guarded role opened.

Steps, all in this one invocation: verify the suite checksums, verify the selections, fit / select / calibrate every candidate (existing models included) on
train / val / cal, open test and each OOD role once with final=True and score every candidate on that single opening, write ONE results JSON and the access log
(ACCESS_LOG.jsonl next to suite_manifest.json, or --access-log).

Also in the one run: two product baseline arms (`product:live_shipped` = fit_engine_models(hypotheses=False), `product:live_fixed` = fit_live_bench_models(supply_v=12.0);
detection-only, added after the selections and before any guarded access, recorded as such in the results); a completeness check of every candidate x role
(fpr_definitions + bootstrap CIs, per-kind / per-severity / latency tables, confusion / ECE / abstention, and for forecasting candidates forecast, forecast_by_horizon and
the paired model-minus-persistence MAE / RMSE CIs); and a gzip sidecar `<results>.raw.json.gz` with the raw per-experiment outputs (flags, scores, episodes, decisions,
ground-truth activity per window, forecast origins), whose SHA256 is in the results.

--dry-run does the same, identically, with `val` standing in for every guarded role: no guarded file is opened or hashed, no access-log line is written, and the
results say so. The real run is NOT performed by this script unless --dry-run is absent.
"""
import argparse
import gzip
import hashlib
import importlib
import importlib.util
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import p2_common as C  # noqa: E402,I001

from torqva.analysis import sim_evaluation as se  # noqa: E402
from torqva.simulation import feature_contract as fc  # noqa: E402

REPO = C.REPO
SELECTION_DIR = REPO / "docs" / "reports" / "ai-intelligence-v2" / "selection"
SCHEMA = "torqva.p2.selection/1"
GUARDED = ("test", "ood_motor", "ood_operating", "ood_faults", "ood")


class PreflightError(RuntimeError):
    pass


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def read_sums(path: Path) -> dict:
    out = {}
    for ln in path.read_text(encoding="utf-8").splitlines():
        ln = ln.strip()
        if ln:
            h, name = ln.split(None, 1)
            out[name.lstrip("*").strip()] = h.lower()
    return out


def verify_suite(manifest: Path, dry: bool) -> dict:
    """sha256sum -c equivalent over the suite's SHA256SUMS. In a dry run the files of guarded roles are neither opened nor hashed."""
    root = manifest.parent
    sums = read_sums(root / "SHA256SUMS")
    checked = skipped = 0
    for name, h in sums.items():
        guarded = any(name.split("/")[0] == r for r in GUARDED)
        if dry and guarded and not name.endswith("ROLE_GUARDED.json"):
            skipped += 1
            continue
        p = root / name
        if not p.is_file() or sha256_file(p) != h:
            raise PreflightError(f"suite file {name} is missing or differs from SHA256SUMS")
        checked += 1
    man = json.loads(manifest.read_text(encoding="utf-8"))
    for r in GUARDED:
        d = root / man["roles"][r]["dir"]
        if not (d / se.ds.GUARD_MARKER).is_file():
            raise PreflightError(f"guarded role {r} has no {se.ds.GUARD_MARKER}")
    return {"checked": checked, "skipped_guarded_in_dry_run": skipped, "suite_id": man["suite_id"], "manifest_sha256": sha256_file(manifest),
            "sums_sha256": sha256_file(root / "SHA256SUMS")}


def load_selections(sel_dir: Path) -> list:
    if not sel_dir.is_dir():
        return []
    sums_file = sel_dir / "SHA256SUMS"
    files = sorted(p for p in sel_dir.glob("*.json"))
    if files and not sums_file.is_file():
        raise PreflightError(f"{sel_dir} has selection files but no SHA256SUMS")
    sums = read_sums(sums_file) if sums_file.is_file() else {}
    sels = []
    for p in files:
        if p.name not in sums:
            raise PreflightError(f"selection file {p.name} has no recorded SHA256 in SHA256SUMS")
        if sha256_file(p) != sums[p.name]:
            raise PreflightError(f"selection file {p.name} differs from its recorded SHA256")
        sel = json.loads(p.read_text(encoding="utf-8"))
        if sel.get("schema") != SCHEMA or not sel.get("candidate_id") or not sel.get("factory"):
            raise PreflightError(f"{p.name}: not a {SCHEMA} selection (needs candidate_id and factory)")
        resolved = {}
        for a in sel.get("artifacts", []):
            ap = Path(a["path"])
            ap = ap if ap.is_absolute() else REPO / ap
            if not ap.is_file():
                raise PreflightError(f"{p.name}: artifact {a['path']} is missing")
            if sha256_file(ap) != a["sha256"].lower():
                raise PreflightError(f"{p.name}: artifact {a['path']} differs from its recorded SHA256")
            resolved[a["path"]] = str(ap)
        sel["_artifacts"], sel["_file"], sel["_sha256"] = resolved, p.name, sums[p.name]
        sels.append(sel)
    ids = [s["candidate_id"] for s in sels]
    if len(set(ids)) != len(ids):
        raise PreflightError("duplicate candidate_id in the selections")
    return sels


def build_candidate(sel: dict) -> se.Candidate:
    if sel.get("factory_file"):
        fp = REPO / sel["factory_file"]
        if not any(a["path"] == sel["factory_file"] for a in sel.get("artifacts", [])):
            raise PreflightError(f"{sel['_file']}: factory_file must be listed in artifacts so its SHA256 is verified")
        spec = importlib.util.spec_from_file_location(f"p2_cand_{sel['candidate_id']}", fp)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        fn = getattr(mod, sel["factory"])
    else:
        mod_name, _, fn_name = sel["factory"].partition(":")
        fn = getattr(importlib.import_module(mod_name), fn_name)
    cand = fn(sel)
    if not isinstance(cand, se.Candidate):
        raise PreflightError(f"{sel['_file']}: the factory did not return a sim_evaluation.Candidate")
    cand.name = sel["candidate_id"]
    use = se.feature_usage(cand)
    if not use["declared"]:
        raise PreflightError(f"{sel['candidate_id']}: the candidate does not declare feature_columns")
    if use["forbidden_columns"]:
        raise PreflightError(f"{sel['candidate_id']}: reads forbidden model inputs {use['forbidden_columns']}")
    return cand


class LiveArm(se.ExistingModelsCandidate):
    """Product baseline arms (baselines, NOT selections), built from the current code and fitted in this run:
    live_shipped  fit_engine_models(hypotheses=False): the ce3be2e live behaviour (a bare engine at its 13.4 V nominal);
    live_fixed    fit_live_bench_models(supply_v=12.0): healthy scenario runs at the scenario supply voltage.
    Both are DETECTION-ONLY (no hypothesis model, no forecaster): the live service has no transferred diagnosis for them, and the detection arms are what is compared."""

    def __init__(self, kind: str):
        super().__init__("as_deployed", models={}, forecast=False)
        if kind not in ("live_shipped", "live_fixed"):
            raise ValueError(kind)
        self.kind, self.name = kind, f"product:{kind}"

    def fit(self, train, val=None):
        if self.kind == "live_shipped":
            self.det, self.tt, self.hm, self.info = se.fit_engine_models(hypotheses=False)
        else:
            self.det, self.tt, self.info = se.fit_live_bench_models(supply_v=12.0)
            self.hm = None
        self.pred = None
        self.info = {**self.info, "arm": self.kind, "detection_only": True}
        return self.info


def product_arms() -> list:
    return [LiveArm("live_shipped"), LiveArm("live_fixed")]


REQUIRED_ALWAYS = ("fpr_definitions", "bootstrap", "feature_usage")


def check_completeness(results: dict, forecasting: set) -> dict:
    """Every candidate x role must hold the full set of sections the final report needs; `forecasting` names the candidates that must also hold the forecast sections."""
    missing = []
    for role, per in results.items():
        for cand, r in per.items():
            def need(ok, what):
                if not ok:
                    missing.append(f"{role}/{cand}: {what}")
            for k in REQUIRED_ALWAYS:
                need(k in r, k)
            b = r.get("bootstrap", {})
            for k in ("fpr_all_healthy", "event_recall_all_events", "macro_f1", "window_recall_scored"):
                need(k in b and ("ci95" in b[k]), f"bootstrap.{k}.ci95")
            e = r.get("extended", {})
            for k in ("per_fault_kind", "per_severity", "latency_s", "breakdowns", "non_single_events", "healthy_transient", "events"):
                need(k in e, f"extended.{k}")
            ce = e.get("classification_extended", {})
            for k in ("confusion", "calibration", "abstention", "macro_f1", "balanced_accuracy", "per_class"):
                need(k in ce, f"classification_extended.{k}")
            need("coverage" in ce.get("abstention", {}) and "accuracy_when_confident" in ce.get("abstention", {}), "abstention coverage / accuracy")
            if cand in forecasting:
                for k in ("forecast", "forecast_by_horizon", "forecast_paired"):
                    need(k in r, k)
                need(bool(r.get("forecast_paired", {}).get("signals")), "forecast_paired.signals (empty)")
    return {"ok": not missing, "missing": missing, "checked_candidates": sorted({c for per in results.values() for c in per}), "forecasting_candidates": sorted(forecasting)}


def existing_candidates() -> list:
    out = []
    for nm, kw in (("as_deployed", dict(mode="as_deployed")), ("engine_fitted|thermal=fit", dict(mode="engine_fitted", thermal="fit")),
                   ("engine_fitted|thermal=engine", dict(mode="engine_fitted", thermal="engine"))):
        c = se.ExistingModelsCandidate(**kw, forecast=False)
        c.name = "existing:" + nm
        out.append(c)
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--suite", required=True, help="path of suite_manifest.json")
    ap.add_argument("--out", required=True, help="results JSON (must not exist)")
    ap.add_argument("--purpose", default="")
    ap.add_argument("--access-log", default=None)
    ap.add_argument("--selection-dir", default=str(SELECTION_DIR))
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    manifest, out = Path(a.suite).resolve(), Path(a.out)
    dry = a.dry_run
    if out.exists():
        raise SystemExit(f"{out} exists: a results file is never overwritten")
    if not dry and not a.purpose:
        raise SystemExit("a real run needs --purpose")
    log = Path(a.access_log) if a.access_log else se.access_log_path(None, manifest)
    if not dry and log.exists():
        opened = [r for r in se.read_access_log(log) if r.get("role") in GUARDED or str(r.get("role", "")).startswith("ood")]
        if opened:
            raise SystemExit(f"{log} already records {len(opened)} guarded access(es): the guarded roles are opened once")
    t0 = time.time()
    try:
        suite_check = verify_suite(manifest, dry)
        sels = load_selections(Path(a.selection_dir))
        cands = existing_candidates() + product_arms() + [build_candidate(s) for s in sels]
    except PreflightError as e:
        raise SystemExit(f"PREFLIGHT FAILED, nothing was opened or scored: {e}")
    names = [c.name for c in cands]
    if len(set(names)) != len(names):
        raise SystemExit("PREFLIGHT FAILED: candidate names collide")
    print("preflight ok:", suite_check, "candidates:", names, flush=True)
    roles = list(GUARDED)
    role_map = {r: "val" for r in roles} if dry else None
    guarded_at_start = 0 if not log.exists() else len([r for r in se.read_access_log(log) if r.get("role") in GUARDED])
    res = se.run_candidates(cands, str(manifest), score_roles=roles, final=not dry, access_log=log, purpose=a.purpose or "dry run", role_map=role_map,
                            progress=lambda m: print(round(time.time() - t0), "s", m, flush=True), keep_raw=True)
    # the raw per-experiment outputs go to a sidecar beside the results (gzip JSON), its SHA256 is recorded in the results
    raw = {role: {c: r.pop("raw") for c, r in per.items() if "raw" in r} for role, per in res["results"].items()}
    out.parent.mkdir(parents=True, exist_ok=True)
    side = out.with_name(out.name[:-5] + ".raw.json.gz" if out.name.endswith(".json") else out.name + ".raw.json.gz")
    with gzip.GzipFile(side, "wb", mtime=0) as f:                                      # mtime 0: byte-reproducible
        f.write(json.dumps({"schema": "torqva.p2.final_run.raw/1", "dry_run": dry, "roles": raw}, separators=(",", ":")).encode("utf-8"))
    del raw
    forecasting = {"existing:as_deployed"} | {s["candidate_id"] for s in sels if s.get("responsibility") == "prediction"}
    comp = check_completeness(res["results"], forecasting)
    if not comp["ok"]:
        print("WARNING: results are incomplete:", comp["missing"][:20], flush=True)
    doc = {"label": "SIMULATION PERFORMANCE - not physical validation", "schema": "torqva.p2.final_run/1", "dry_run": dry,
           "dry_run_note": "val stood in for every guarded role; no guarded file was opened, hashed or logged" if dry else None, "purpose": a.purpose,
           "suite": suite_check, "selections": [{"file": s["_file"], "sha256": s["_sha256"], "candidate_id": s["candidate_id"],
                                                 "artifacts": {x["path"]: x["sha256"] for x in s.get("artifacts", [])}} for s in sels],
           "baseline_arms": {"names": [c.name for c in product_arms()], "kind": "baselines, not selections: built from the current code and fitted inside this run",
                             "added_after_selection": True, "added_before_any_guarded_access": guarded_at_start == 0,
                             "guarded_accesses_logged_at_start": guarded_at_start,
                             "hypothesis_model": "none: detection-only arms (no diagnosis, no forecaster)"},
           "raw_sidecar": {"file": side.name, "sha256": sha256_file(side), "bytes": side.stat().st_size,
                           "contents": "per role and candidate: per experiment window times, flags (1/0/null), scores, alarm episodes [start, confirm, last_flag, normal], decisions, ground-truth obs / link per window, classes, forecast origins"},
           "completeness": comp,
           "candidates": names, "feature_usage": {c.name: se.feature_usage(c) for c in cands},
           "code_sha256": {p.name: sha256_file(p) for p in (Path(__file__), Path(se.__file__), Path(fc.__file__))},
           "access_log": None if dry else str(log), "access_log_lines": None if dry else se.read_access_log(log),
           "fit": res["fit"], "results": res["results"], "wall_s": round(time.time() - t0, 1)}
    out.write_text(json.dumps(doc, indent=1, default=str), encoding="utf-8")
    print("wrote", out, "dry_run" if dry else "FINAL", flush=True)


if __name__ == "__main__":
    main()
