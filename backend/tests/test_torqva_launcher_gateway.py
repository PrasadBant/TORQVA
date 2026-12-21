"""The dev launcher, the HTTPS gateway's lifecycle and the device-link peer rule under a REAL uvicorn server.

FastAPI's TestClient never runs uvicorn's proxy-header middleware, which is why the peer tests in test_torqva_device_link.py did not see this: uvicorn trusts a loopback
peer's X-Forwarded-For by default and rewrites the client address to it, so the board (named in that header by the gateway) arrived as a non-loopback peer and was refused
as "not the local gateway". The launcher starts the backend with --no-proxy-headers; these tests run the real server both ways. No hardware, no serial port: loopback only."""
import os
import re
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
import uvicorn
from fastapi import FastAPI
from websockets.exceptions import InvalidStatus
from websockets.sync.client import connect

from torqva.access.auth import TokenAuth
from torqva.api.routes import create_router, install_error_handlers
from torqva.service import SimulationService
from test_torqva_device_link import ENTRIES, LINK

REPO = Path(__file__).resolve().parents[2]
DEV = REPO / "scripts" / "development" / "dev.mjs"
GATEWAY_DIR = REPO / "scripts" / "development"


@pytest.fixture
def served(monkeypatch):
    """A real uvicorn server on an ephemeral loopback port serving the real router; ``start(**uvicorn_options)`` returns (service, port)."""
    monkeypatch.setenv("TORQVA_DEVICE_LINK", "1")
    monkeypatch.delenv("TORQVA_DEVICE_LINK_PEERS", raising=False)             # only the loopback peer (the gateway on this machine) may open the link
    monkeypatch.delenv("FORWARDED_ALLOW_IPS", raising=False)                  # uvicorn's own default: trust forwarded headers from 127.0.0.1
    running = []

    def start(**options):
        svc = SimulationService()
        app = FastAPI()
        app.include_router(create_router(svc, TokenAuth(ENTRIES)))
        install_error_handlers(app)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", **options))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        deadline = time.monotonic() + 15
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.05)
        assert server.started, "the test server did not start"
        running.append((svc, server, thread))
        return svc, port

    yield start
    for svc, server, thread in running:
        if svc.bridge.connected:
            svc.bridge.disconnect("test end")
        server.should_exit = True
        thread.join(10)


def link_events(svc):
    return svc.bridge.link.status()["events"]


def test_uvicorns_default_would_refuse_the_board_which_is_why_the_launcher_turns_proxy_headers_off(served):
    svc, port = served()                                                      # uvicorn's defaults, as `python -m uvicorn main:app` runs
    with pytest.raises(InvalidStatus) as e:
        connect(f"ws://127.0.0.1:{port}{LINK}", additional_headers={"X-Forwarded-For": "10.71.51.41"}, open_timeout=10)
    assert e.value.response.status_code == 403
    refused = [x for x in link_events(svc) if x.get("kind") == "refused"]
    assert refused and refused[-1]["reason"] == "PEER_NOT_ALLOWED" and refused[-1]["remote"] == "10.71.51.41"       # the board's address had replaced the peer's


def test_with_proxy_headers_off_the_gateway_peer_is_loopback_and_the_board_is_the_forwarded_address(served):
    svc, port = served(proxy_headers=False)                                    # what --no-proxy-headers sets
    with connect(f"ws://127.0.0.1:{port}{LINK}", additional_headers={"X-Forwarded-For": "10.71.51.41"}, open_timeout=10):
        deadline = time.monotonic() + 10
        while not (svc.bridge.connected and svc.bridge.link.status()["remote"]) and time.monotonic() < deadline:       # the link manager records the remote just after the bridge connects
            time.sleep(0.05)
        assert svc.bridge.connected
        assert svc.bridge.link.status()["remote"] == "10.71.51.41"                # attributed to the board (the forwarded address), not to the gateway's loopback peer
    assert not [x for x in link_events(svc) if x.get("kind") == "refused"]


def test_the_peer_rule_is_unchanged_a_header_alone_never_admits_anyone(served):
    """The rule is the socket peer, not the header: the route trusts X-Forwarded-For only from a loopback peer. Without a loopback peer no header helps, which is
    exactly what the existing unit test pins (a non-loopback peer is refused whatever it sends); here the peer policy itself is exercised for the addresses a LAN
    attacker would claim."""
    from torqva.device import device_link as dl
    for claimed in ("127.0.0.1", "::1", "10.71.51.41"):
        assert dl.link_peer_allowed(claimed, {}) is (claimed in ("127.0.0.1", "::1"))
    assert not dl.link_peer_allowed("10.71.51.41", {"TORQVA_DEVICE_LINK_PEERS": ""})


# ------------------------------------------------------------------ the launcher

def launcher_text() -> str:
    return DEV.read_text(encoding="utf-8")


def test_the_launcher_starts_the_backend_without_proxy_headers():
    text = launcher_text()
    line = next(ln for ln in text.splitlines() if "'uvicorn'" in ln and "'main:app'" in ln)
    assert "'--no-proxy-headers'" in line


def test_the_launcher_takes_the_gateway_address_from_the_shared_resolver_not_its_own_guess():
    text = launcher_text()
    assert "torqva.device.lan_address" in text and "'--ensure-cert'" in text
    assert "detectedLanHost" not in text and "os.networkInterfaces" not in text        # the second, order-based detector is gone: one resolver


def test_every_child_of_the_launcher_runs_through_the_guard():
    text = launcher_text()
    assert len(re.findall(r"\bspawn\(", text)) == 1                                    # the one place a child is started is run(), so none can bypass the guard
    spawn_line = next(ln for ln in text.splitlines() if re.search(r"\bspawn\(", ln))
    assert "process_guard.py" in text and "guard, '--', cmd" in spawn_line
    runs = [ln for ln in text.splitlines() if ln.startswith("run(") or ln.lstrip().startswith("run(")]
    assert len(runs) == 3                                                               # backend, frontend, gateway


def test_the_gateway_has_no_lifecycle_flag_of_its_own_the_guard_is_the_one_mechanism():
    assert "exit-when-stdin" not in (GATEWAY_DIR / "ota_https_gateway.py").read_text(encoding="utf-8")


# ------------------------------------------------------------------ nothing outlives its launcher

GUARD = GATEWAY_DIR / "process_guard.py"


def alive(pid: int) -> bool:
    """Is this process id alive? Never ``os.kill(pid, 0)``: on Windows that terminates the process instead of testing it."""
    if os.name == "nt":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True, text=True, timeout=30).stdout
        return f'"{pid}"' in out
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def end(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=30)
    else:
        try:
            os.kill(pid, 9)
        except OSError:
            pass


def wait_until(cond, seconds=20.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(0.2)
    return cond()


CHILD = """
import os, subprocess, sys, time
grand = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
open(sys.argv[1], "w").write(f"{os.getpid()} {grand.pid}")
time.sleep(300)
"""

LAUNCHER = """
import subprocess, sys, time
guard = subprocess.Popen([sys.executable, sys.argv[1], "--", sys.executable, "-c", sys.argv[2], sys.argv[3]])
open(sys.argv[3] + ".guard", "w").write(str(guard.pid))
time.sleep(300)
"""


def test_killing_the_launcher_outright_ends_the_command_its_children_and_the_guard(tmp_path):
    """The case a signal handler cannot cover: the launcher is terminated with no chance to clean up. A throwaway launcher starts the guard, the guard
    starts a command that starts a child of its own; only the launcher is killed (no process-tree kill) and every other process must disappear."""
    pids_file = tmp_path / "pids"
    launcher = subprocess.Popen([sys.executable, "-c", LAUNCHER, str(GUARD), CHILD, str(pids_file)])
    pids = []
    try:
        assert wait_until(lambda: pids_file.exists() and len(pids_file.read_text().split()) == 2 and Path(str(pids_file) + ".guard").exists())
        child, grandchild = (int(x) for x in pids_file.read_text().split())
        guard = int(Path(str(pids_file) + ".guard").read_text())
        pids = [child, grandchild, guard]
        assert all(alive(p) for p in pids) and launcher.poll() is None              # everything runs while the launcher lives
        launcher.kill()                                                              # TerminateProcess / SIGKILL on the launcher alone
        launcher.wait(timeout=10)
        assert wait_until(lambda: not any(alive(p) for p in pids), 20), [p for p in pids if alive(p)]
    finally:
        for p in pids:
            if alive(p):
                end(p)
        if launcher.poll() is None:
            launcher.kill()


def run_guard(args, stdin=subprocess.DEVNULL):
    return subprocess.Popen([sys.executable, str(GUARD), "--", *args], stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def test_the_guard_ends_its_command_when_the_launcher_ends_and_exits_cleanly(tmp_path):
    out = tmp_path / "out"
    launcher = subprocess.Popen([sys.executable, "-c", LAUNCHER_PRINTING, str(GUARD), str(out)])
    try:
        assert wait_until(lambda: out.exists() and len(out.read_text().split()) >= 2)
        guard_pid, child_pid = (int(x) for x in out.read_text().split())
        launcher.terminate()
        launcher.wait(timeout=10)
        assert wait_until(lambda: not alive(guard_pid) and not alive(child_pid), 20)
    finally:
        launcher.kill()


LAUNCHER_PRINTING = """
import subprocess, sys, time
g = subprocess.Popen([sys.executable, sys.argv[1], "--", sys.executable, "-c", "import os,sys,time; open(sys.argv[1],'a').write(str(os.getpid())+chr(10)); time.sleep(300)", sys.argv[2]])
open(sys.argv[2], "w").write(str(g.pid) + chr(10))
time.sleep(300)
"""


def test_the_guard_passes_the_commands_own_exit_status_on():
    for code in (0, 3, 7):
        p = run_guard([sys.executable, "-c", f"import sys; sys.exit({code})"])
        assert p.wait(timeout=30) == code                                           # the launcher reacts to a child's exit, so the real status must survive the guard


@pytest.mark.skipif(os.name != "nt", reason="NTSTATUS exit codes are a Windows behaviour")
def test_the_guard_passes_a_windows_ntstatus_exit_on_instead_of_crashing():
    # Seen 21 Dec 2026: Vite ended with an NTSTATUS code above 2**31 - 1 and the guard died with "OverflowError: Python int too large to convert
    # to C int" in os._exit, so the launcher saw code 1 and the real status was lost.
    p = run_guard([sys.executable, "-c", "import os; os._exit(-1073741510)"])         # 0xC000013A, STATUS_CONTROL_C_EXIT
    assert p.wait(timeout=30) == 0xC000013A


def test_the_guard_reports_a_missing_command_and_bad_usage():
    p = subprocess.run([sys.executable, str(GUARD), "--"], capture_output=True, text=True, timeout=30)
    assert p.returncode == 2 and "usage" in p.stderr
    q = subprocess.run([sys.executable, str(GUARD), "--", "no-such-program-torqva"], capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
    assert q.returncode == 127 and "could not start" in q.stderr
