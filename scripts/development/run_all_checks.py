"""Run the repository's independent checks concurrently and report each one.

    python scripts/development/run_all_checks.py                 # backend pytest (xdist), vitest, vite build, integrity
    python scripts/development/run_all_checks.py --workers 8     # fix the pytest worker count (default: tuned to the machine)
    python scripts/development/run_all_checks.py --only backend integrity
    python scripts/development/run_all_checks.py --native        # ALSO the firmware host tests, as a separate step AFTER everything else
    python scripts/development/run_all_checks.py --e2e frontend/e2e/x.e2e.mjs   # ALSO the named browser scenarios (servers must already run)

Every check's full output goes to <logdir>/<name>.log (default: a temp folder, printed at the end). A failing check is never hidden: its last lines
are printed, the summary says FAIL and the exit code is 1. Nothing here opens a serial port or touches hardware.

--native runs `pio test -e native`, which DELETES firmware/.pio/build/fitl, edge_host and esp32s3_uart that the backend tests need. It therefore runs
only when asked, only after the concurrent checks have finished, and is always followed by a rebuild of those three environments.
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NPX = "npx.cmd" if os.name == "nt" else "npx"


def default_workers() -> int:
    """Physical-ish cores minus headroom for vitest/vite running at the same time; xdist gains little past about 10 on this suite
    (the slowest single test is the floor), and every worker imports torch/onnx (about 0.5 GB each)."""
    n = os.cpu_count() or 2
    return max(2, min(10, n - 2))


class Check:
    def __init__(self, name: str, cmd: list[str], cwd: Path, env: dict | None = None):
        self.name, self.cmd, self.cwd, self.env = name, cmd, cwd, env or {}
        self.code: int | None = None
        self.seconds = 0.0
        self.log: Path | None = None
        self.skipped: str | None = None


def run_check(c: Check, logdir: Path) -> None:
    c.log = logdir / f"{c.name}.log"
    env = {**os.environ, "PYTHONUTF8": "1", **c.env}
    t0 = time.monotonic()
    try:
        with open(c.log, "w", encoding="utf-8", errors="replace") as fh:
            fh.write("$ " + " ".join(c.cmd) + f"\n(cwd {c.cwd})\n\n")
            fh.flush()
            c.code = subprocess.run(c.cmd, cwd=c.cwd, env=env, stdout=fh, stderr=subprocess.STDOUT).returncode
    except FileNotFoundError as e:
        c.code = 127
        c.log.write_text(f"could not start: {e}\n", encoding="utf-8")
    c.seconds = time.monotonic() - t0


def tail(path: Path, n: int = 25) -> str:
    try:
        return "\n".join(path.read_text(encoding="utf-8", errors="replace").splitlines()[-n:])
    except OSError:
        return "(no log)"


def build_checks(a) -> list[Check]:
    py = sys.executable
    checks = {
        "backend": Check("backend", [py, "-m", "pytest", "backend/tests", "-q", "-p", "no:cacheprovider", "-rs", "--durations=15",
                                     "-n", str(a.workers), "--dist", "loadgroup"], ROOT),
        "vitest": Check("vitest", [NPX, "vitest", "run"], ROOT / "frontend"),
        "vite-build": Check("vite-build", [NPX, "vite", "build"], ROOT / "frontend"),
        "integrity": Check("integrity", [py, "scripts/check_repo_integrity.py"], ROOT),
    }
    if a.workers <= 1:
        checks["backend"].cmd = [x for x in checks["backend"].cmd if x not in ("-n", str(a.workers), "--dist", "loadgroup")]
    return [checks[k] for k in (a.only or checks.keys())]


def native_step(logdir: Path) -> list[Check]:
    """Sequential and explicit. `pio test -e native` removes the native build dirs, so rebuild every one the backend tests use."""
    pio = [sys.executable, "-m", "platformio"]
    fw = ROOT / "firmware"
    steps = [Check("native-tests", pio + ["test", "-e", "native"], fw)]
    for env_name in ("fitl", "edge_host", "esp32s3_uart"):
        steps.append(Check(f"rebuild-{env_name}", pio + ["run", "-e", env_name], fw))
    return steps


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--workers", type=int, default=default_workers(), help="pytest-xdist workers (1 = serial)")
    ap.add_argument("--only", nargs="+", choices=["backend", "vitest", "vite-build", "integrity"], help="run only these checks")
    ap.add_argument("--native", action="store_true", help="after the concurrent checks: pio native tests, then rebuild fitl/edge_host/esp32s3_uart")
    ap.add_argument("--e2e", nargs="+", metavar="SCRIPT", help="browser scenario scripts (node) to run after the concurrent checks; servers must already be running")
    ap.add_argument("--logdir", type=Path, help="where the per-check logs go (default: a new temp folder)")
    a = ap.parse_args()

    logdir = a.logdir or Path(tempfile.mkdtemp(prefix="torqva-checks-"))
    logdir.mkdir(parents=True, exist_ok=True)
    checks = build_checks(a)
    for c in checks:
        if shutil.which(c.cmd[0]) is None and not Path(c.cmd[0]).exists():
            c.skipped = f"{c.cmd[0]} not found"
    t_all = time.monotonic()
    print(f"running {len(checks)} checks concurrently (pytest workers: {a.workers}, cpus: {os.cpu_count()}); logs: {logdir}", flush=True)

    threads = []
    for c in checks:
        if c.skipped:
            c.code = 127
            continue
        th = threading.Thread(target=run_check, args=(c, logdir))
        th.start()
        threads.append(th)
    for th in threads:
        th.join()

    sequential: list[Check] = []
    if a.e2e:
        sequential += [Check(f"e2e-{Path(s).stem}", ["node", s], ROOT / "frontend") for s in a.e2e]
    if a.native:
        sequential += native_step(logdir)
    for c in sequential:             # the rebuilds run even when the native test failed: it deleted the dirs either way
        run_check(c, logdir)
        checks.append(c)

    total = time.monotonic() - t_all
    print("\n%-22s %-6s %9s" % ("check", "result", "seconds"))
    failed = []
    for c in checks:
        ok = c.code == 0
        print("%-22s %-6s %9.1f%s" % (c.name, "PASS" if ok else "FAIL", c.seconds, f"   ({c.skipped})" if c.skipped else ""))
        if not ok:
            failed.append(c)
    print("%-22s %-6s %9.1f" % ("TOTAL wall-clock", "", total))
    for c in failed:
        print(f"\n--- {c.name} FAILED (exit {c.code}); last lines of {c.log}:\n{tail(c.log) if c.log else c.skipped}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
