"""Start the isolated, software-only review stack (backend + Vite) on ports you choose, without editing scripts/development/p78_review_env.py.

p78_review_env.py hard-codes backend port 8012 and, by default, the CORS origin http://127.0.0.1:5181. When an older review stack still holds 8012/5181
this wrapper starts the SAME environment (throw-away state directory, synthetic fixtures, every store redirected, no device autoconnect) on other ports:

    PYTHONUTF8=1 TORQVA_COPILOT=0 python scripts/testing/p2c_review_stack.py                  # defaults: backend 8032, Vite 5191
    PYTHONUTF8=1 python scripts/testing/p2c_review_stack.py --backend-port 8042 --ui-port 5201
    python scripts/testing/p2c_review_stack.py --check-ports                                  # print which ports are free and exit

It refuses 8000 and 5173 (the owner's dev stack) and 8012 / 5181 (the older review stack). It never opens a serial port: p78_review_env sets
TORQVA_AUTOCONNECT=0 and redirects the device config and key files into the throw-away directory. Stop it with Ctrl+C (the Vite child is terminated too).
The state directory is printed as "[p78-review] isolated state: <dir>"; pass it to the e2e script as TORQVA_STATE_DIR.
"""
from __future__ import annotations

import argparse
import importlib
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FORBIDDEN = {8000, 5173, 8012, 5181}


def port_free(p: int) -> bool:
    for host in ("127.0.0.1", "::1"):
        try:
            with socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_STREAM) as s:
                s.settimeout(0.3)
                if s.connect_ex((host, p)) == 0:
                    return False
        except OSError:
            pass
    return True


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--backend-port", type=int, default=8032)
    ap.add_argument("--ui-port", type=int, default=5191)
    ap.add_argument("--check-ports", action="store_true")
    a = ap.parse_args()
    if a.check_ports:
        for p in sorted(FORBIDDEN | {a.backend_port, a.ui_port}):
            print(f"{p}: {'free' if port_free(p) else 'IN USE'}{'  (reserved, never used by a review)' if p in FORBIDDEN else ''}")
        return 0
    for p in (a.backend_port, a.ui_port):
        if p in FORBIDDEN:
            print(f"refusing port {p}: reserved for the owner's dev stack or the older review stack")
            return 2
        if not port_free(p):
            print(f"port {p} is in use; choose another with --backend-port / --ui-port")
            return 2
    sys.path.insert(0, str(ROOT / "scripts" / "development"))
    p78 = importlib.import_module("p78_review_env")
    # p78_review_env does not redirect the simulation model cache, and backend/main.py registers the REAL backend/data: without this a review run writes
    # backend/data/sim_model_cache (found in the Phase 2 correction pass). A throw-away cache also makes every review start cold, which is what is measured.
    import tempfile
    os.environ.setdefault("TORQVA_SIM_MODEL_CACHE", tempfile.mkdtemp(prefix="torqva-p2c-simcache-"))
    os.environ["TORQVA_REVIEW_ORIGINS"] = f"http://127.0.0.1:{a.ui_port},http://localhost:{a.ui_port}"
    real_run = subprocess.run

    def run_on_chosen_port(cmd, *args, **kw):
        cmd = [str(a.backend_port) if (i and cmd[i - 1] == "--port") else c for i, c in enumerate(cmd)]
        return real_run(cmd, *args, **kw)

    p78.subprocess.run = run_on_chosen_port        # only the module's own reference; the global subprocess.run is untouched
    vite_env = dict(os.environ, TORQVA_VITE_PROXY_TARGET=f"http://127.0.0.1:{a.backend_port}", VITE_TORQVA_DEV_TOKEN=p78.TOKEN)
    vite = subprocess.Popen(["node", "node_modules/vite/bin/vite.js", "--port", str(a.ui_port), "--host", "127.0.0.1", "--strictPort"],
                            cwd=str(ROOT / "frontend"), env=vite_env, stdin=subprocess.PIPE)   # Vite exits when its stdin closes; keep a pipe open
    print(f"[p2c-review] UI http://127.0.0.1:{a.ui_port}  backend http://127.0.0.1:{a.backend_port}  token {p78.TOKEN}", flush=True)
    try:
        p78.main()                                     # blocks until Ctrl+C
    except KeyboardInterrupt:
        pass
    finally:
        vite.terminate()
        time.sleep(1)
        if vite.poll() is None:
            vite.kill()
    return 0


if __name__ == "__main__":
    sys.exit(main())
