"""The three testing workflows of the repository. Each check's full output goes to <logdir>/<name>.log; a failing check is never hidden.

    python scripts/development/run_all_checks.py fast            # while developing: tests of what you changed, a few smoke tests, integrity. NOT a regression run
    python scripts/development/run_all_checks.py                 # complete regression: every backend and frontend test, production build, integrity
    python scripts/development/run_all_checks.py release         # the complete regression, then browser checks, stress, crash recovery and endurance
    python scripts/development/run_all_checks.py release --plan  # print what a workflow would run and stop (works for all three)

    --workers N            pytest-xdist workers (default: chosen from the cores and the free memory; 1 = serial)
    --since REV            fast: also count what changed since this commit (default: uncommitted changes only)
    --only backend ...     full: run only these checks
    --endurance-minutes N  release: length of the endurance run (default 60)
    --native               full, release: ALSO the firmware host tests, as a separate step AFTER everything else
    --e2e SCRIPT ...       full, release: ALSO these browser scenarios (servers must already run)
    --no-sandbox           run the checks without the operating-system sandbox

On Windows the backend, frontend, build and integrity checks run in the sandbox of scripts/testing/sandbox.py: they cannot write to the repository or to
the real data, whatever program does the writing. The production build then goes to a scratch folder and frontend/dist is left as it was. The native,
release and --e2e steps run outside the sandbox.

The complete regression counts: every test pytest collects must appear in the results exactly once, or the workflow fails. Results are never cached.
Nothing here opens a serial port or touches hardware. docs/testing/TESTING_WORKFLOWS.md says when to use which workflow.

--native runs `pio test -e native`, which DELETES firmware/.pio/build/fitl, edge_host and esp32s3_uart that the backend tests need. It therefore runs
only when asked, only after the other checks have finished, and is always followed by a rebuild of those three environments.
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "testing"))
import sandbox                                              # noqa: E402

NPX = "npx.cmd" if os.name == "nt" else "npx"
PYTEST = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-rs"]
# About 30 tests skip silently without these binaries, so a complete regression does not start without them.
BINARIES = ("firmware/.pio/build/fitl/program.exe", "firmware/.pio/build/edge_host/program.exe")
# The fast workflow always runs these: operator control, the simulation clock, storage isolation and the model store, a few seconds together.
SMOKE = ("test_direct_operator_control.py", "test_torqva_sim_clock.py", "test_torqva_p2c_model_store.py", "test_torqva_p2_physical_payload.py")
# Measured 23 Dec 2026: the suite's peak per worker, and what must stay free for the frontend check that runs beside it (Vitest needs 2.5 GB).
WORKER_GB, KEEP_FREE_GB = 0.42, 2.5


def free_gb() -> float | None:
    try:
        import psutil
        return psutil.virtual_memory().available / 2**30
    except ImportError:
        return None


def default_workers() -> int:
    """Two thirds of the logical cores (the frontend checks run at the same time), at most 8, and never more than the free memory holds."""
    n = max(2, min(8, (os.cpu_count() or 2) * 2 // 3))
    gb = free_gb()
    return n if gb is None else max(1, min(n, int((gb - KEEP_FREE_GB) / WORKER_GB)))


class Check:
    def __init__(self, name: str, cmd: list[str], cwd: Path, env: dict | None = None, scratch: Path | None = None):
        self.name, self.cmd, self.cwd, self.env = name, cmd, cwd, env or {}
        self.scratch = scratch                              # set: the check runs in the sandbox and can write only there
        self.code: int | None = None
        self.seconds = 0.0
        self.peak_mb = 0.0
        self.log: Path | None = None
        self.skipped: str | None = None


def sample_memory(pid: int, c: Check, stop: threading.Event) -> None:
    """Peak resident memory of the check's process tree."""
    try:
        import psutil
        p = psutil.Process(pid)
    except Exception:                                    # noqa: BLE001 - no psutil, or already finished
        return
    while not stop.wait(1.0):
        total = 0
        try:
            for q in [p, *p.children(recursive=True)]:
                try:
                    total += q.memory_info().rss
                except psutil.Error:
                    pass
        except psutil.Error:
            return
        c.peak_mb = max(c.peak_mb, total / 2**20)


def run_check(c: Check, logdir: Path) -> None:
    c.log = logdir / f"{c.name}.log"
    env = {**os.environ, "PYTHONUTF8": "1", **c.env}
    t0 = time.monotonic()
    stop = threading.Event()
    try:
        with open(c.log, "w", encoding="utf-8", errors="replace") as fh:
            fh.write("$ " + " ".join(c.cmd) + f"\n(cwd {c.cwd})\n\n")
            fh.flush()
            if c.scratch:
                p = sandbox.start(c.cmd, c.cwd, env, c.scratch, fh)
            else:
                p = subprocess.Popen(c.cmd, cwd=c.cwd, env=env, stdout=fh, stderr=subprocess.STDOUT)
            try:
                threading.Thread(target=sample_memory, args=(p.pid, c, stop), daemon=True).start()
                c.code = p.wait()
            finally:
                if c.scratch:
                    p.close()                               # nothing the check started stays behind
    except (FileNotFoundError, sandbox.SandboxError) as e:
        c.code = 127
        c.log.write_text(f"could not start: {e}\n", encoding="utf-8")
    finally:
        stop.set()
    c.seconds = time.monotonic() - t0


def run_together(checks: list[Check], logdir: Path) -> None:
    """Everything at the same time, except the frontend checks: those run one after another. Together they need 4 GB beside the backend suite, which takes
    longer than all of them, so running them at once would only raise the peak memory."""
    threads, frontend = [], []
    for c in checks:
        if shutil.which(c.cmd[0]) is None and not Path(c.cmd[0]).exists():
            c.skipped, c.code = f"{c.cmd[0]} not found", 127
            continue
        if c.name.startswith("vit"):
            frontend.append(c)
        else:
            threads.append(threading.Thread(target=run_check, args=(c, logdir)))
    threads.append(threading.Thread(target=lambda: [run_check(c, logdir) for c in frontend]))
    for t in threads:
        t.start()
    for t in threads:
        t.join()


def tail(path: Path, n: int = 25) -> str:
    try:
        return "\n".join(path.read_text(encoding="utf-8", errors="replace").splitlines()[-n:])
    except OSError:
        return "(no log)"


# ------------------------------------------------------------------------------------------------------------------- complete regression
def frontend_command(tool: str, args: list[str], scratch: Path | None) -> list[str]:
    """Vite and Vitest write beside their config, under node_modules and into dist. Sandboxed, they get a config in the scratch that imports the real one
    and moves the cache and the build output there; node runs them directly, because npx writes to the npm cache."""
    if not scratch:
        return [NPX, tool, *args]
    entry = {"vite": "node_modules/vite/bin/vite.js", "vitest": "node_modules/vitest/vitest.mjs"}[tool]
    return ["node", entry, *args, "--config", str(scratch / "vite.sandbox.config.mjs")]


def write_frontend_config(scratch: Path) -> None:
    path = lambda p: json.dumps(p.as_posix())
    (scratch / "vite.sandbox.config.mjs").write_text(
        f"import base from {path(ROOT / 'frontend' / 'vite.config.js')};\n"
        f"export default {{ ...base, root: {path(ROOT / 'frontend')}, cacheDir: {path(scratch / 'vite-cache')},\n"
        f"  build: {{ ...base.build, outDir: {path(scratch / 'dist')}, emptyOutDir: true }},"
        f"  test: {{ ...base.test, cache: {{ dir: {path(scratch / 'vitest-cache')} }} }} }};\n", encoding="utf-8")


def full_checks(a, logdir: Path, scratch: Path | None = None) -> list[Check]:
    par = ["-n", str(a.workers), "--dist", "loadgroup"] if a.workers > 1 else []
    checks = {
        "backend": Check("backend", [*PYTEST, "backend/tests", "--durations=15", *par, f"--junitxml={(scratch or logdir) / 'backend.xml'}"], ROOT),
        "backend-manifest": Check("backend-manifest", [sys.executable, "-m", "pytest", "backend/tests", "--collect-only", "-q", "-p", "no:cacheprovider", "-p", "no:xdist"], ROOT),
        "vitest": Check("vitest", frontend_command("vitest", ["run"], scratch), ROOT / "frontend"),
        "vite-build": Check("vite-build", frontend_command("vite", ["build"], scratch), ROOT / "frontend"),
        "integrity": Check("integrity", [sys.executable, "scripts/check_repo_integrity.py"], ROOT),
    }
    names = list(checks) if not a.only else [n for n in checks if n in a.only or (n == "backend-manifest" and "backend" in a.only)]
    return [checks[n] for n in names]


def reconcile(manifest_log: Path, junit: Path) -> tuple[bool, str]:
    """Every collected test must have exactly one result."""
    ids = [ln.strip() for ln in manifest_log.read_text(encoding="utf-8", errors="replace").splitlines() if ln.startswith("backend/tests/") and "::" in ln]
    want = collections.Counter()
    for i in ids:
        path, _, rest = i.partition("::")
        *classes, name = rest.split("::") if "[" not in rest else [*rest[:rest.index("[")].split("::")[:-1], rest[:rest.index("[")].split("::")[-1] + rest[rest.index("["):]]
        want[(".".join([path[:-3].replace("/", "."), *classes]), name)] += 1
    got, state = collections.Counter(), collections.Counter()
    try:
        cases = list(ET.parse(junit).getroot().iter("testcase"))
    except (OSError, ET.ParseError) as e:
        return False, f"no readable results: {e}"
    for tc in cases:
        cls, name = tc.get("classname", ""), tc.get("name", "")
        if (cls, name) not in want:                        # xdist appends @<group> to the name under --dist loadgroup
            name = name.rpartition("@")[0]
        got[(cls, name)] += 1
        kinds = {ch.tag for ch in tc}
        state["failed" if "failure" in kinds else "error" if "error" in kinds else "skipped" if "skipped" in kinds else "passed"] += 1
    lost, extra = want - got, got - want
    text = f"collected {sum(want.values())}, results {len(cases)}: " + ", ".join(f"{state[k]} {k}" for k in ("passed", "failed", "error", "skipped"))
    if lost or extra:
        text += f"; WITHOUT A RESULT {sum(lost.values())} {[k[1] for k in list(lost)[:5]]}; UNEXPECTED {sum(extra.values())} {[k[1] for k in list(extra)[:5]]}"
    return bool(want) and not lost and not extra, text


def native_checks() -> list[Check]:
    """Sequential and explicit. `pio test -e native` removes the native build dirs, so rebuild every one the backend tests use."""
    pio = [sys.executable, "-m", "platformio"]
    fw = ROOT / "firmware"
    return [Check("native-tests", pio + ["test", "-e", "native"], fw)] + [Check(f"rebuild-{e}", pio + ["run", "-e", e], fw) for e in ("fitl", "edge_host", "esp32s3_uart")]


# ------------------------------------------------------------------------------------------------------------------- fast workflow
def git(*args: str) -> list[str]:
    r = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        raise SystemExit(r.stderr.strip())
    return [x for x in r.stdout.splitlines() if x.strip()]


def changed_files(since: str | None) -> list[str]:
    out = set(git("diff", "--name-only", since or "HEAD")) | set(git("ls-files", "--others", "--exclude-standard"))
    return sorted(out)


def related_backend_tests(changed: list[str]) -> list[str]:
    """Changed test files, and the test files that name a changed module. Direct use only: that is why this is not a regression run."""
    tests = {p.name: p.read_text(encoding="utf-8", errors="replace") for p in (ROOT / "backend" / "tests").glob("test_*.py")}
    pick = {n for n in SMOKE if n in tests} | {Path(f).name for f in changed if f.startswith("backend/tests/test_") and Path(f).name in tests}
    for f in changed:
        if f.startswith("backend/tests/") and not Path(f).name.startswith("test_") and f.endswith(".py"):
            pick |= {n for n, t in tests.items() if re.search(rf"\b{re.escape(Path(f).stem)}\b", t)}
        if f.startswith("backend/torqva/") and f.endswith(".py"):
            parts = f[len("backend/"):-3].split("/")
            if parts[-1] == "__init__":
                parts = parts[:-1]
            pkg, mod = ".".join(parts[:-1]), parts[-1]
            rx = re.compile(rf"\b{re.escape('.'.join(parts))}\b|from {re.escape(pkg)} import [^\n]*\b{re.escape(mod)}\b")
            pick |= {n for n, t in tests.items() if rx.search(t)}
    return sorted(f"backend/tests/{n}" for n in pick)


def fast_checks(a, scratch: Path | None = None) -> list[Check]:
    changed = changed_files(a.since)
    tests = related_backend_tests(changed)
    workers = min(a.workers, 6, max(1, len(tests)))
    checks = [Check("backend-related", [*PYTEST, *tests, *(["-n", str(workers), "--dist", "loadgroup"] if workers > 1 else [])], ROOT),
              Check("integrity", [sys.executable, "scripts/check_repo_integrity.py"], ROOT)]
    fe = [f[len("frontend/"):] for f in changed if f.startswith("frontend/") and f.endswith((".js", ".jsx", ".css")) and "/e2e/" not in f and (ROOT / f).exists()]
    if fe:
        checks.append(Check("vitest-related", frontend_command("vitest", ["related", "--run", *fe], scratch), ROOT / "frontend"))
    print(f"fast workflow: {len(changed)} changed files, {len(tests)} backend test files, {len(fe)} frontend files", flush=True)
    return checks


# ------------------------------------------------------------------------------------------------------------------- release workflow
def release_checks(a, logdir: Path, dist: str = "dist") -> list[Check]:
    """After the complete regression, one at a time: these measure time and memory, so nothing else may run beside them."""
    rel = ROOT / "scripts" / "testing" / "reliability"
    py = sys.executable
    return [Check("browser-3d-lifecycle", ["node", "e2e/reliability-3d.mjs", dist, str(logdir / "reliability-3d.json")], ROOT / "frontend"),
            Check("stress", [py, "stress.py", "--out", str(logdir / "stress.json")], rel),
            Check("crash-recovery", [py, "recovery.py", "--out", str(logdir / "recovery.json")], rel),
            Check("endurance", [py, "endurance.py", "--minutes", str(a.endurance_minutes), "--out", str(logdir / "endurance.json")], rel)]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("workflow", nargs="?", choices=["fast", "full", "release"], default="full")
    ap.add_argument("--workers", type=int, default=None)
    ap.add_argument("--since", metavar="REV")
    ap.add_argument("--only", nargs="+", choices=["backend", "vitest", "vite-build", "integrity"])
    ap.add_argument("--endurance-minutes", type=float, default=60.0)
    ap.add_argument("--native", action="store_true")
    ap.add_argument("--e2e", nargs="+", metavar="SCRIPT")
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--logdir", type=Path, help="where the logs go (default: a new temp folder)")
    ap.add_argument("--no-sandbox", action="store_true", help="let the checks write wherever the code tells them to")
    a = ap.parse_args()
    if a.only and a.workflow != "full":
        ap.error("--only applies to the full workflow")
    a.workers = a.workers or default_workers()

    logdir = (a.logdir or Path(tempfile.mkdtemp(prefix="torqva-checks-"))).resolve()
    logdir.mkdir(parents=True, exist_ok=True)
    sandboxed = not a.no_sandbox and sandbox.available()
    if a.no_sandbox:
        print("WARNING: --no-sandbox: nothing at operating-system level stops a test or a program it starts from writing the real data.", flush=True)
    elif not sandboxed:
        print(f"no operating-system sandbox: {sandbox.unavailable_reason()}", flush=True)
    scratch, models = None, None
    try:
        if sandboxed:
            if a.plan:
                scratch = Path("<scratch>")
            else:
                try:
                    scratch = sandbox.new_scratch()
                    # The fitted models outlive the run: every run would otherwise fit them again.
                    models = sandbox.low_folder(Path(tempfile.gettempdir()) / "torqva-sandbox-models")
                    sandbox.run([sys.executable, "-c", "pass"], ROOT, scratch=scratch, timeout=120)
                except sandbox.SandboxError as e:
                    print(f"sandbox: {e}\nNothing was run. --no-sandbox runs the checks unprotected.")
                    return 2
                write_frontend_config(scratch)
        return run_workflow(a, logdir, scratch, models)
    finally:
        if scratch and scratch.is_dir():
            sandbox.remove_tree(scratch)


def run_workflow(a, logdir: Path, scratch: Path | None, models: Path | None) -> int:
    checks = fast_checks(a, scratch) if a.workflow == "fast" else full_checks(a, logdir, scratch)
    for c in checks:
        c.scratch = scratch
        if models:
            c.env["TORQVA_TEST_MODEL_CACHE"] = str(models)
    after = release_checks(a, logdir, str(scratch / "dist") if scratch else "dist") if a.workflow == "release" else []
    after += [Check(f"e2e-{Path(s).stem}", ["node", str(Path(s).resolve())], ROOT / "frontend") for s in a.e2e or []]
    after += native_checks() if a.native else []
    if a.plan:
        for c in checks + after:
            print(f"{c.name}{' [sandbox]' if c.scratch else ''}: {' '.join(c.cmd)}")
        return 0
    lost = [b for b in BINARIES if not (ROOT / b).exists()]
    if lost and any(c.name == "backend" for c in checks):
        print("missing firmware host binaries, about 30 tests would skip: " + ", ".join(lost) + "\nbuild them: cd firmware && python -m platformio run -e fitl -e edge_host")
        return 2

    t_all = time.monotonic()
    print(f"{a.workflow}: {len(checks)} checks together, {len(after)} after them (pytest workers {a.workers}, cpus {os.cpu_count()}, "
          f"free memory {free_gb() or 0:.1f} GB); logs: {logdir}", flush=True)
    if scratch:
        print("the checks run in the operating-system sandbox" + (f"; not sandboxed: {', '.join(c.name for c in after)}" if after else ""), flush=True)
    (logdir / "backend.xml").unlink(missing_ok=True)         # never reconcile the results of an earlier run
    run_together(checks, logdir)
    if scratch and (scratch / "backend.xml").is_file():
        shutil.copyfile(scratch / "backend.xml", logdir / "backend.xml")
    notes = {}
    for c in checks:
        if c.name == "backend-manifest" and c.code == 0:
            ok, notes["backend"] = reconcile(c.log, logdir / "backend.xml")
            if not ok:
                c.code = 1
                notes[c.name] = "the results do not account for every collected test"
    if a.workflow == "release" and any(c.code for c in checks):
        print("the regression failed, so the release checks were not started")
        after = [c for c in after if c.name.startswith(("native", "rebuild"))]
    for c in after:                          # the rebuilds run even when the native test failed: it deleted the dirs either way
        run_check(c, logdir)
        checks.append(c)

    print("\n%-22s %-6s %9s %9s" % ("check", "result", "seconds", "peak MB"))
    failed = [c for c in checks if c.code != 0]
    for c in checks:
        note = c.skipped or notes.get(c.name)
        print("%-22s %-6s %9.1f %9.0f%s" % (c.name, "PASS" if c.code == 0 else "FAIL", c.seconds, c.peak_mb, f"   ({note})" if note else ""))
    print("%-22s %-6s %9.1f" % ("TOTAL wall-clock", "", time.monotonic() - t_all))
    if a.workflow == "fast":
        print("This was the fast workflow: it does not replace the complete regression (run without arguments).")
    for c in failed:
        print(f"\n--- {c.name} FAILED (exit {c.code}); last lines of {c.log}:\n{tail(c.log) if c.log else c.skipped}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
