"""Phase 2 final corrections, task A: measure what the backend does at boot and at the first Simulation start.

Boots `main:app` on an ISOLATED port (default 8014) with every store pointed at a throw-away directory (never backend/data, never the owner's 8000/5173 or the
review env's 8012/5181), then samples, every 0.5 s: the server process's CPU seconds and resident memory, and the latency of one cheap authenticated route.
It stops only the process it started, by PID. Hardware is never touched (TORQVA_AUTOCONNECT=0, no serial port is opened).

  python scripts/simulation/p2c_startup_measure.py boot  --label before --seconds 90 --out boot_before.json
  python scripts/simulation/p2c_startup_measure.py start --label after  --cache cold --out start_cold.json      (boot, wait for ready, run a scenario)
  python scripts/simulation/p2c_startup_measure.py start --label after  --cache warm --cache-dir <dir from the cold run> --out start_warm.json

Numbers are what this laptop measured at that moment (other agents share the CPU); they are indicative, not benchmarks.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
TOKEN = os.environ.get("TORQVA_DEV_TOKEN", "torqva-local-dev-token")


def isolated_env(root: Path, port: int, cache_dir: Path | None) -> dict:
    env = dict(os.environ)
    env.update({
        "PYTHONUTF8": "1",
        "TORQVA_TOKENS": json.dumps([{"sha256": hashlib.sha256(TOKEN.encode()).hexdigest(), "user": "measure", "role": "admin"}]),
        "TORQVA_ALLOW_PUBLIC_DEV_TOKEN": "1", "TORQVA_AUTOCONNECT": "0", "TORQVA_COPILOT": "0", "TORQVA_DEVICE_LINK": "0",
        "TORQVA_SESSIONS_DIR": str(root / "sessions"), "TORQVA_SIM_DATASETS_DIR": str(root / "sim_datasets"),
        "TORQVA_CONTINUOUS_FILE": str(root / "continuous.json"), "TORQVA_BENCHMARK_FILE": str(root / "benchmark.json"),
        "TORQVA_INCIDENTS_FILE": str(root / "incidents.json"), "TORQVA_REFERENCES_FILE": str(root / "references.json"),
        "TORQVA_RECOVERY_FILE": str(root / "recovery.json"), "TORQVA_PREDICTIONS_FILE": str(root / "predictions.json"),
        "TORQVA_INTERVENTIONS_FILE": str(root / "interventions.json"), "TORQVA_INVESTIGATIONS_FILE": str(root / "investigations.json"),
        "TORQVA_DEVICE_KEYS_FILE": str(root / "device_keys.json"), "TORQVA_DEVICE_CONFIG_FILE": str(root / "device_config.json"),
        "TORQVA_PROVISIONING_HISTORY": str(root / "wifi_history.json"), "TORQVA_HARDWARE_FILE": str(root / "hardware_state.json"),
        "TORQVA_CALIBRATION_FILE": str(root / "hardware_calibration.json"), "TORQVA_NETWORKS_FILE": str(root / "saved_networks.json"),
        "TORQVA_LINK_LOG": str(root / "link_log"), "TORQVA_SECRETS_DIR": str(root / "secrets"), "TORQVA_FIRMWARE_DIR": str(root / "firmware"),
        "TORQVA_DATA_DIR": str(root / "data"),                                  # honoured by the corrected code; ignored by the older tree
        "TORQVA_CORS_ORIGINS": f"http://127.0.0.1:{port + 1}",
    })
    if cache_dir is not None:
        env["TORQVA_SIM_MODEL_CACHE"] = str(cache_dir)
    for k in ("PYTEST_CURRENT_TEST",):
        env.pop(k, None)
    return env


def call(port: int, method: str, path: str, body: dict | None = None, timeout: float = 120.0):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method, data=(json.dumps(body).encode() if body is not None else None),
                                 headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"})
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = r.read()
            return r.status, time.perf_counter() - t0, data
    except urllib.error.HTTPError as e:
        return e.code, time.perf_counter() - t0, e.read()
    except Exception as e:                                        # noqa: BLE001 - not up yet
        return 0, time.perf_counter() - t0, str(e).encode()


def tree_cpu_rss(p: psutil.Process):
    procs = [p] + p.children(recursive=True)
    cpu = rss = 0.0
    for q in procs:
        try:
            t = q.cpu_times()
            cpu += t.user + t.system
            rss += q.memory_info().rss
        except psutil.Error:
            pass
    return cpu, rss


def pct(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(q * (len(xs) - 1))))] if xs else None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("phase", choices=["boot", "start"])
    ap.add_argument("--label", default="run")
    ap.add_argument("--port", type=int, default=8014)
    ap.add_argument("--seconds", type=float, default=90.0)
    ap.add_argument("--cache-dir", default=None)
    ap.add_argument("--cache", default="n/a")
    ap.add_argument("--scenario", default="healthy_baseline")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    if a.port in (8000, 5173, 8012, 5181):
        raise SystemExit("those ports belong to the owner or to the review environment")
    root = Path(tempfile.mkdtemp(prefix="torqva-startup-measure-"))
    cache_dir = Path(a.cache_dir) if a.cache_dir else None
    env = isolated_env(root, a.port, cache_dir)
    log = open(root / "server.log", "w", encoding="utf-8")
    t_launch = time.perf_counter()
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", str(a.port), "--no-proxy-headers"],
                            cwd=str(BACKEND), env=env, stdout=log, stderr=subprocess.STDOUT)
    ps = psutil.Process(proc.pid)
    samples, lat, ready_s, auth_ready_s, peak_rss = [], [], None, None, 0.0
    sim = None
    try:
        deadline = time.perf_counter() + a.seconds
        next_t = time.perf_counter()
        while time.perf_counter() < deadline and proc.poll() is None:
            now = time.perf_counter()
            cpu, rss = tree_cpu_rss(ps)
            peak_rss = max(peak_rss, rss)
            st, dt, _ = call(a.port, "GET", "/api/torqva/me", timeout=5.0)
            if st == 200:
                if auth_ready_s is None:
                    auth_ready_s = now - t_launch
                lat.append(dt * 1000.0)
            if ready_s is None and call(a.port, "GET", "/api/health", timeout=2.0)[0] == 200:
                ready_s = time.perf_counter() - t_launch
            samples.append({"t": round(now - t_launch, 2), "cpu_s": round(cpu, 2), "rss_mb": round(rss / 1e6, 1), "me_status": st, "me_ms": round(dt * 1000.0, 1)})
            if a.phase == "start" and sim is None and auth_ready_s is not None:
                t0 = time.perf_counter()
                st2, dt2, body = call(a.port, "POST", f"/api/torqva/simulation/scenarios/{a.scenario}/run", {"require_human_approval": False}, timeout=600.0)
                sim = {"status": st2, "first_start_s": round(dt2, 2), "started_at_s": round(t0 - t_launch, 2), "body_head": body[:300].decode("utf-8", "replace")}
                for _ in range(3):
                    st3, _, b3 = call(a.port, "GET", "/api/torqva/simulation/models/status", timeout=10.0)
                    if st3 == 200:
                        sim["model_status"] = json.loads(b3)
                        break
                break
            next_t += 0.5
            time.sleep(max(0.0, next_t - time.perf_counter()))
        cpu_end, rss_end = tree_cpu_rss(ps)
        out = {"label": a.label, "phase": a.phase, "port": a.port, "cache": a.cache, "window_s": round(time.perf_counter() - t_launch, 1),
               "time_to_ready_s": None if ready_s is None else round(ready_s, 2), "time_to_authenticated_route_s": None if auth_ready_s is None else round(auth_ready_s, 2),
               "cpu_seconds_total": round(cpu_end, 2), "peak_rss_mb": round(peak_rss / 1e6, 1), "rss_end_mb": round(rss_end / 1e6, 1),
               "latency_ms_authenticated_route": {"route": "GET /api/torqva/me", "n": len(lat), "p50": None if not lat else round(statistics.median(lat), 1),
                                                  "p95": None if not lat else round(pct(lat, 0.95), 1), "max": None if not lat else round(max(lat), 1)},
               "first_simulation_start": sim, "samples_every_0.5s": samples,
               "method": "psutil process-tree CPU seconds (user+system) and RSS sampled every 0.5 s from process launch; latency of GET /api/torqva/me every 0.5 s; "
                         "isolated state directory; AUTOCONNECT=0; one server, other agents were using the CPU concurrently",
               "python": sys.version.split()[0], "state_dir": str(root)}
    finally:
        if proc.poll() is None:
            ps.terminate()
            try:
                ps.wait(10)
            except psutil.TimeoutExpired:
                ps.kill()
        log.close()
    Path(a.out).write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(json.dumps({k: v for k, v in out.items() if k != "samples_every_0.5s"}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
