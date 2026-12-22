"""Batched, resumable, memory-bounded run of the backend test suite, with a reconciliation against the collected manifest.

Why: one pytest process for the whole suite (2 468 tests, about 12 minutes) was stopped by Claude Code for low system memory. This runner keeps each pytest
process small and short: it splits the collected test files into NON-OVERLAPPING file-level batches of bounded size and runs each batch in its own
process, one after another (no xdist, no parallelism). At the end it checks that every collected node id was executed exactly once.

What it does
  1. Collects:   python -m pytest backend/tests --collect-only -q   ->  <out>/manifest.json   (node ids grouped by file, collection errors, git HEAD)
  2. Plans:      file-level batches, at most --max-files files and --max-nodes node ids each (a single file bigger than --max-nodes is its own batch)
  3. Runs:       python -m pytest <files of the batch> -p no:cacheprovider -p no:xdist -rs --junitxml=<out>/batch_NNN.xml
                 sampling the peak RSS of the whole pytest process tree (psutil if installed, else PowerShell)
  4. Records:    <out>/batch_NNN.json (counts, duration, peak RSS, exit code) and <out>/batch_NNN.nodes.jsonl (one line per executed node id)
  5. Resumes:    a batch whose batch_NNN.json says "done" and whose file list is unchanged is skipped on the next invocation
  6. Reconciles: <out>/summary.json and a printed table: collected / executed / passed / failed / skipped / errors / unexecuted

It never opens a serial port: the tests run under backend/tests/conftest.py, which isolates hardware (AGENTS.md rule 1). It starts no backend, no browser.
Needs the Edge AI toolchain (torch, onnx, onnxruntime, scipy, scikit-learn) like the full suite does.

Before the real run: firmware/.pio/build/fitl/program.exe and firmware/.pio/build/edge_host/program.exe must exist (`pio test -e native` deletes them;
rebuild with `pio run -e fitl` and `pio run -e edge_host`), or about 30 tests skip silently. This script only CHECKS that they exist; it never builds.

Usage (from the repository root, with PYTHONUTF8=1):
    python scripts/testing/p2c_batched_pytest.py --plan                 # collect (once) and print the batch plan; runs no test
    python scripts/testing/p2c_batched_pytest.py                        # run every batch not yet done
    python scripts/testing/p2c_batched_pytest.py --reconcile-only       # re-read the outputs and print the summary
    python scripts/testing/p2c_batched_pytest.py --rerun-incomplete-solo  # re-run files of incomplete batches one file per process
Options: --out DIR  --max-files N  --max-nodes N  --min-free-mb N  --batch-timeout S  --fresh (discard old outputs)  --allow-missing-binaries
Exit code: 0 when every collected node id was executed and none failed or errored; 1 otherwise.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUT = Path(r"C:\Users\vishu\Downloads\Torqva-data\phase2\correction\batched_pytest")
TESTS = "backend/tests"
BINARIES = [ROOT / "firmware/.pio/build/fitl/program.exe", ROOT / "firmware/.pio/build/edge_host/program.exe"]


# ----------------------------------------------------------------------------------------------------------------------------------------------
# Plugin half: when pytest loads this module with `-p p2c_batched_pytest`, it appends one JSON line per executed node id to $TORQVA_P2C_NODELOG.
# Importing the module for the runner half has no effect on pytest.
# ----------------------------------------------------------------------------------------------------------------------------------------------
_RANK = {"passed": 0, "xpassed": 0, "xfailed": 1, "skipped": 2, "failed": 3, "error": 4}
_seen: dict = {}


def pytest_runtest_logreport(report):  # pragma: no cover - runs inside the pytest child
    log = os.environ.get("TORQVA_P2C_NODELOG")
    if not log:
        return
    nid, when = report.nodeid, report.when
    outcome = None
    reason = ""
    if report.skipped:
        if hasattr(report, "wasxfail"):
            outcome = "xfailed"
        else:
            outcome = "skipped"
            lr = getattr(report, "longrepr", None)
            reason = str(lr[2]) if isinstance(lr, tuple) and len(lr) == 3 else str(lr or "")
    elif report.failed:
        outcome = "error" if when in ("setup", "teardown") else "failed"
    elif when == "call":
        outcome = "xpassed" if hasattr(report, "wasxfail") else "passed"
    if outcome is None:
        return
    prev = _seen.get(nid)
    if prev is not None and _RANK[prev] >= _RANK[outcome]:
        return
    _seen[nid] = outcome
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"nodeid": nid, "outcome": outcome, "when": when, "reason": reason[:300]}) + "\n")


# ----------------------------------------------------------------------------------------------------------------------------------------------
# Runner half
# ----------------------------------------------------------------------------------------------------------------------------------------------
def sh(cmd, **kw):
    return subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace", **kw)


def git_head() -> str:
    try:
        return sh(["git", "rev-parse", "HEAD"]).stdout.strip()
    except Exception:
        return "unknown"


def free_mb() -> float | None:
    try:
        import psutil
        return psutil.virtual_memory().available / 1048576
    except Exception:
        return None


def collect(out: Path) -> dict:
    """Run --collect-only -q and write manifest.json. Node ids are the lines that contain '::'."""
    env = dict(os.environ, PYTHONUTF8="1")
    r = subprocess.run([sys.executable, "-m", "pytest", TESTS, "--collect-only", "-q", "-p", "no:cacheprovider", "-p", "no:xdist"], cwd=str(ROOT),
                       capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)
    ids = [ln.strip() for ln in r.stdout.splitlines() if "::" in ln and not ln.startswith((" ", "=", "-", "E "))]
    errors = [ln.strip() for ln in r.stdout.splitlines() if ln.startswith("ERROR ")]
    summary = next((ln.strip() for ln in reversed(r.stdout.splitlines()) if re.search(r"\d+ tests? collected|collected \d+|error", ln)), "")
    files: dict[str, list[str]] = {}
    for nid in ids:
        files.setdefault(nid.split("::", 1)[0].replace("\\", "/"), []).append(nid.replace("\\", "/"))
    man = {"schema": "torqva.p2c.manifest/1", "created": time.strftime("%Y-%m-%dT%H:%M:%S"), "git_head": git_head(), "pytest_exit_code": r.returncode,
           "collect_summary_line": summary, "n_nodes": len(ids), "n_files": len(files), "collection_errors": errors, "files": files}
    if len(set(ids)) != len(ids):
        man["duplicate_node_ids"] = [k for k, v in Counter(ids).items() if v > 1][:50]
    (out / "manifest.json").write_text(json.dumps(man, indent=1), encoding="utf-8")
    if r.returncode not in (0,):
        (out / "collect.stdout.txt").write_text(r.stdout + "\n--- stderr ---\n" + r.stderr, encoding="utf-8")
    return man


def plan(man: dict, max_files: int, max_nodes: int) -> list[dict]:
    batches, cur, cur_n = [], [], 0
    for f in sorted(man["files"]):
        n = len(man["files"][f])
        if cur and (len(cur) >= max_files or cur_n + n > max_nodes):
            batches.append(cur)
            cur, cur_n = [], 0
        cur.append(f)
        cur_n += n
    if cur:
        batches.append(cur)
    out = []
    for i, fs in enumerate(batches, 1):
        out.append({"index": i, "files": fs, "nodes": sum(len(man["files"][f]) for f in fs),
                    "plan_hash": hashlib.sha256("|".join(fs).encode()).hexdigest()[:16]})
    return out


class RssSampler(threading.Thread):
    """Peak resident set of the process tree rooted at pid (psutil if available, else PowerShell)."""

    def __init__(self, pid: int, period: float = 0.5):
        super().__init__(daemon=True)
        self.pid, self.period, self.peak_mb, self.stop_evt, self.method = pid, period, 0.0, threading.Event(), "psutil"
        try:
            import psutil  # noqa: F401
        except Exception:
            self.method = "powershell"

    def _psutil(self) -> float:
        import psutil
        try:
            p = psutil.Process(self.pid)
            procs = [p] + p.children(recursive=True)
        except Exception:
            return 0.0
        tot = 0
        for q in procs:
            try:
                tot += q.memory_info().rss
            except Exception:
                pass
        return tot / 1048576

    def _powershell(self) -> float:
        ps = ("$ids=@(%d); $all=Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId; $n=1; while($n -gt 0){$n=0; "
              "foreach($p in $all){ if(($ids -contains $p.ParentProcessId) -and -not ($ids -contains $p.ProcessId)){ $ids+=$p.ProcessId; $n++ } } }; "
              "(Get-Process -Id $ids -ErrorAction SilentlyContinue | Measure-Object WorkingSet64 -Sum).Sum" % self.pid)
        try:
            r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=20)
            return float(r.stdout.strip() or 0) / 1048576
        except Exception:
            return 0.0

    def run(self):
        while not self.stop_evt.is_set():
            self.peak_mb = max(self.peak_mb, self._psutil() if self.method == "psutil" else self._powershell())
            self.stop_evt.wait(self.period if self.method == "psutil" else 3.0)


def read_nodes(path: Path) -> dict:
    res = {}
    if path.exists():
        for ln in path.read_text(encoding="utf-8").splitlines():
            try:
                d = json.loads(ln)
            except Exception:
                continue
            prev = res.get(d["nodeid"])
            if prev is None or _RANK[d["outcome"]] >= _RANK[prev["outcome"]]:
                res[d["nodeid"]] = d
    return res


def run_batch(out: Path, b: dict, args, tag: str | None = None) -> dict:
    name = tag or f"batch_{b['index']:03d}"
    nodelog, junit, logf = out / f"{name}.nodes.jsonl", out / f"{name}.xml", out / f"{name}.log"
    for p in (nodelog, junit, logf, out / f"{name}.json"):
        if p.exists():
            p.unlink()
    env = dict(os.environ, PYTHONUTF8="1", TORQVA_P2C_NODELOG=str(nodelog), PYTHONPATH=os.pathsep.join([str(Path(__file__).resolve().parent), os.environ.get("PYTHONPATH", "")]))
    env.pop("PYTEST_ADDOPTS", None)
    cmd = [sys.executable, "-m", "pytest", *b["files"], "-p", "no:cacheprovider", "-p", "no:xdist", "-p", "p2c_batched_pytest", "-rs", "-q",
           f"--junitxml={junit}", "-o", "junit_family=xunit2"]
    t0 = time.time()
    status = "done"
    with open(logf, "w", encoding="utf-8", errors="replace") as lf:
        pr = subprocess.Popen(cmd, cwd=str(ROOT), env=env, stdout=lf, stderr=subprocess.STDOUT)
        smp = RssSampler(pr.pid)
        smp.start()
        try:
            code = pr.wait(timeout=args.batch_timeout)
        except subprocess.TimeoutExpired:
            subprocess.run(["taskkill", "/PID", str(pr.pid), "/T", "/F"], capture_output=True)
            code, status = -9, "timeout"
        smp.stop_evt.set()
        smp.join(timeout=5)
    nodes = read_nodes(nodelog)
    cnt = Counter(v["outcome"] for v in nodes.values())
    if status == "done" and code not in (0, 1):          # 2 interrupted, 3 internal error, 4 usage, 5 nothing collected, or killed
        status = "incomplete"
    rec = {"index": b["index"], "name": name, "plan_hash": b["plan_hash"], "files": b["files"], "expected_nodes": b["nodes"], "exit_code": code, "status": status,
           "duration_s": round(time.time() - t0, 1), "peak_rss_mb": round(smp.peak_mb, 0), "rss_method": smp.method,
           "executed": len(nodes), **{k: cnt.get(k, 0) for k in ("passed", "failed", "skipped", "error", "xfailed", "xpassed")}}
    (out / f"{name}.json").write_text(json.dumps(rec, indent=1), encoding="utf-8")
    return rec


def reconcile(out: Path, man: dict) -> dict:
    expected = {n for ns in man["files"].values() for n in ns}
    executed, batches, skip_reasons = {}, [], Counter()
    for p in sorted(out.glob("batch_*.json")):
        rec = json.loads(p.read_text(encoding="utf-8"))
        batches.append(rec)
        nodes = read_nodes(out / (rec["name"] + ".nodes.jsonl"))
        for nid, d in nodes.items():
            nid = nid.replace("\\", "/")
            if nid in executed:
                executed[nid]["duplicate"] = True            # executed in two batches: files overlapped or a batch was re-run
            else:
                executed[nid] = d
            if d["outcome"] == "skipped":
                skip_reasons[re.sub(r"^.*?:\d+:\s*", "", d.get("reason", "")).strip()[:120] or "(no reason)"] += 1
    cnt = Counter(v["outcome"] for v in executed.values())
    unexecuted = sorted(expected - set(executed))
    extra = sorted(set(executed) - expected)
    incomplete = [b["name"] for b in batches if b["status"] != "done"]
    s = {"schema": "torqva.p2c.summary/1", "created": time.strftime("%Y-%m-%dT%H:%M:%S"), "manifest_git_head": man.get("git_head"), "current_git_head": git_head(),
         "collected": len(expected), "executed": len(expected & set(executed)), "passed": cnt.get("passed", 0), "failed": cnt.get("failed", 0),
         "skipped": cnt.get("skipped", 0), "errors": cnt.get("error", 0), "xfailed": cnt.get("xfailed", 0), "xpassed": cnt.get("xpassed", 0),
         "unexecuted": len(unexecuted), "executed_not_in_manifest": len(extra), "duplicate_executions": sum(1 for v in executed.values() if v.get("duplicate")),
         "collection_errors": man.get("collection_errors", []), "batches_run": len(batches), "incomplete_batches": incomplete,
         "peak_rss_mb_max": max([b["peak_rss_mb"] for b in batches] or [0]), "total_duration_s": round(sum(b["duration_s"] for b in batches), 1),
         "skip_reasons": dict(skip_reasons.most_common(25)),
         "failed_node_ids": sorted(n for n, v in executed.items() if v["outcome"] in ("failed", "error"))[:200],
         "unexecuted_node_ids_sample": unexecuted[:100], "extra_node_ids_sample": extra[:50]}
    (out / "summary.json").write_text(json.dumps(s, indent=1), encoding="utf-8")
    return s


def print_summary(s: dict) -> None:
    print("\n=== reconciliation against the collected manifest ===")
    for k in ("collected", "executed", "passed", "failed", "skipped", "errors", "xfailed", "xpassed", "unexecuted", "executed_not_in_manifest", "duplicate_executions",
              "batches_run", "peak_rss_mb_max", "total_duration_s"):
        print(f"  {k:28s} {s[k]}")
    if s["manifest_git_head"] != s["current_git_head"]:
        print("  NOTE: HEAD changed since the manifest was collected (uncommitted edits are not visible to this check); re-collect with --fresh if tests were added.")
    if s["collection_errors"]:
        print(f"  COLLECTION ERRORS ({len(s['collection_errors'])}): " + "; ".join(s["collection_errors"][:5]))
    if s["incomplete_batches"]:
        print("  INCOMPLETE batches (killed, timed out or crashed): " + ", ".join(s["incomplete_batches"]))
    if s["skip_reasons"]:
        print("  skip reasons (top):")
        for r, n in list(s["skip_reasons"].items())[:8]:
            print(f"    {n:4d}  {r}")
    for nid in s["failed_node_ids"][:30]:
        print("  FAILED/ERROR", nid)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--max-files", type=int, default=8)
    ap.add_argument("--max-nodes", type=int, default=200)
    ap.add_argument("--min-free-mb", type=float, default=1500, help="wait (up to 10 min) before a batch while available RAM is below this")
    ap.add_argument("--batch-timeout", type=float, default=1800)
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--reconcile-only", action="store_true")
    ap.add_argument("--rerun-incomplete-solo", action="store_true")
    ap.add_argument("--fresh", action="store_true", help="re-collect and discard earlier batch outputs")
    ap.add_argument("--allow-missing-binaries", action="store_true")
    ap.add_argument("--shard", default=None, metavar="I/N", help="run only every N-th batch, starting at I (1-based). Create the manifest first with --plan, start the shards on one --out, then --reconcile-only")
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    if args.fresh:
        for p in list(out.glob("batch_*")) + [out / "manifest.json", out / "summary.json"]:
            if p.exists():
                p.unlink()
    missing = [str(b.relative_to(ROOT)) for b in BINARIES if not b.exists()]
    if missing and not args.plan and not args.reconcile_only:
        print("MISSING firmware binaries (about 30 tests would skip silently): " + ", ".join(missing))
        print("Rebuild with `cd firmware && python -m platformio run -e fitl` and `-e edge_host` (compile only; this script does not).")
        if not args.allow_missing_binaries:
            return 2
    mpath = out / "manifest.json"
    man = json.loads(mpath.read_text(encoding="utf-8")) if mpath.exists() else collect(out)
    print(f"manifest: {man['n_nodes']} node ids in {man['n_files']} files; collection errors: {len(man['collection_errors'])}; HEAD {man['git_head'][:10]}")
    if args.reconcile_only:
        s = reconcile(out, man)
        print_summary(s)
        return 0 if (s["unexecuted"] == 0 and s["failed"] == 0 and s["errors"] == 0 and not s["incomplete_batches"]) else 1
    batches = plan(man, args.max_files, args.max_nodes)
    print(f"plan: {len(batches)} batches (<= {args.max_files} files and <= {args.max_nodes} node ids each; larger files alone)")
    if args.shard:
        i, n = (int(x) for x in args.shard.split("/"))
        batches = batches[i - 1::n]
    if args.plan:
        for b in batches:
            print(f"  batch_{b['index']:03d}  {b['nodes']:4d} nodes  {len(b['files']):2d} files  {', '.join(Path(f).name for f in b['files'][:4])}{' ...' if len(b['files']) > 4 else ''}")
        return 0
    if args.rerun_incomplete_solo:
        solo = []
        for p in sorted(out.glob("batch_[0-9][0-9][0-9].json")):
            rec = json.loads(p.read_text(encoding="utf-8"))
            if rec["status"] != "done":
                for f in rec["files"]:
                    solo.append({"index": rec["index"], "files": [f], "nodes": len(man["files"].get(f, [])), "plan_hash": "solo", "tag": f"solo_{rec['index']:03d}_{Path(f).stem}"})
                p.unlink()
        for b in solo:
            rec = run_batch(out, b, args, tag="batch_" + b["tag"])
            print(f"{b['tag']}: {rec['status']} exit {rec['exit_code']} {rec['passed']}p {rec['failed']}f {rec['skipped']}s {rec['error']}e  {rec['duration_s']}s  peak {rec['peak_rss_mb']:.0f} MB")
    else:
        for b in batches:
            done = out / f"batch_{b['index']:03d}.json"
            if done.exists():
                rec = json.loads(done.read_text(encoding="utf-8"))
                if rec.get("status") == "done" and rec.get("plan_hash") == b["plan_hash"]:
                    print(f"batch_{b['index']:03d}: skipped (done earlier)")
                    continue
            waited = 0
            while (fm := free_mb()) is not None and fm < args.min_free_mb and waited < 600:
                print(f"  waiting: {fm:.0f} MB free < {args.min_free_mb:.0f}")
                time.sleep(20)
                waited += 20
            if (fm := free_mb()) is not None and fm < args.min_free_mb:
                print(f"STOPPING before batch_{b['index']:03d}: only {fm:.0f} MB free. Re-run to resume.")
                break
            rec = run_batch(out, b, args)
            print(f"batch_{b['index']:03d}/{len(batches)}: {rec['status']} exit {rec['exit_code']}  {rec['passed']}p {rec['failed']}f {rec['skipped']}s {rec['error']}e "
                  f"of {rec['expected_nodes']}  {rec['duration_s']}s  peak {rec['peak_rss_mb']:.0f} MB", flush=True)
    s = reconcile(out, man)
    print_summary(s)
    return 0 if (s["unexecuted"] == 0 and s["failed"] == 0 and s["errors"] == 0 and not s["incomplete_batches"]) else 1


if __name__ == "__main__":
    sys.exit(main())
