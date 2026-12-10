"""PlatformIO builds for the Firmware Manager: a worker that never blocks the API, never reads signing credentials and never flashes anything.

Two build paths, chosen by what is being built (not by availability):

* **TORQVA project** (the repository firmware plus the operator's overlay, see ``studio.py``): compiled on the host with the installed PlatformIO Core. The configuration
  and the build script are the repository's own files (the operator edits only validated library specs and ``-D`` definitions), so the operator supplies no script. A
  registry library that is added by spec is third-party code that PlatformIO fetches and builds on the host, and a library can carry its own build script, so adding one
  is an administrator decision with the trust of installing software (pin an exact version rather than a range). Builds run in one persistent project directory per environment, one at a time, at below-normal priority, with a watchdog timeout, with the whole process tree
  killed on cancel or timeout, and with every secret removed from the process environment.
* **Experiment project** (independent firmware that is not the motor controller): compiled only in the isolated ``torqva-pio`` Docker image (no network, read-only root,
  dropped capabilities, memory/CPU/process limits). It never enters the release library and is never deployed; the artifact is for a separate bench board.

A build records the exact source (workspace revision, the firmware's own source fingerprint, environment, flags), verifies the produced image really carries that fingerprint
and the requested version, signs it on the host if a key is ready, and stores it as an immutable release. Compilation success alone is never "deployable".
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import signing
from .firmware import FirmwareError, FirmwareManager, firmware_identity, parse_version, parse_esp_image
from .jobs import JobBook
from .studio import Studio, StudioError, compute_src_hash

BUILD_TIMEOUT_S = int(os.environ.get("TORQVA_BUILD_TIMEOUT_S", "900"))
DOCKER_IMAGE = os.environ.get("TORQVA_PIO_IMAGE", "torqva-pio:latest")

# The environments of firmware/platformio.ini that build the TORQVA firmware for the ESP32-S3 rig. ``kind`` is the profile the image declares in itself.
ENVIRONMENTS: Dict[str, Dict[str, Any]] = {
    "esp32s3_uart_wireless": {"label": "CH343 UART + Wi-Fi link (rig default)", "kind": "motor", "wifi": True, "uart": True, "edge_ai": False},
    "esp32s3_uart_wireless_edge_ai": {"label": "CH343 UART + Wi-Fi link + advisory Edge AI", "kind": "motor", "wifi": True, "uart": True, "edge_ai": True},
    "esp32s3_wireless": {"label": "Native USB + Wi-Fi link", "kind": "motor", "wifi": True, "uart": False, "edge_ai": False},
    "esp32s3_wireless_edge_ai": {"label": "Native USB + Wi-Fi link + advisory Edge AI", "kind": "motor", "wifi": True, "uart": False, "edge_ai": True},
    "esp32s3_uart": {"label": "CH343 UART, USB link only", "kind": "motor", "wifi": False, "uart": True, "edge_ai": False},
    "esp32s3": {"label": "Native USB, USB link only", "kind": "motor", "wifi": False, "uart": False, "edge_ai": False},
    "esp32s3_ota_led_v112": {"label": "OTA LED bench (no motor hardware)", "kind": "bench", "wifi": True, "uart": False, "edge_ai": False},
}
DEFAULT_ENV = "esp32s3_uart_wireless"

DIAGNOSTIC_RE = re.compile(r"^(?P<file>(?:[A-Za-z]:)?[^\s:][^:]*):(?P<line>\d+):(?P<col>\d+):\s*(?P<severity>fatal error|error|warning|note):\s*(?P<message>.+)$")
RAM_RE = re.compile(r"RAM:\s+\[.*?\]\s+([\d.]+)%\s+\(used\s+(\d+)\s+bytes\s+from\s+(\d+)\s+bytes\)")
FLASH_RE = re.compile(r"Flash:\s+\[.*?\]\s+([\d.]+)%\s+\(used\s+(\d+)\s+bytes\s+from\s+(\d+)\s+bytes\)")


class _Duplicate(Exception):
    def __init__(self, job: Dict[str, Any]):
        super().__init__("duplicate")
        self.job = job


class BuildError(Exception):
    def __init__(self, code: str, detail: str, status: int = 400):
        super().__init__(detail)
        self.code, self.detail, self.status = code, detail, status


def compute_build_key(snap: Dict[str, Any], env: str) -> str:
    """The identity of everything that decides what the compiler produces, and the ONLY key by which a stored release may stand in for a new build.

    ``tools/src_hash.py`` (the fingerprint stamped into the image as ``src=``) covers ``platformio.ini`` plus ``src/`` and ``lib/torqva_core/`` and nothing else, so an edited
    ``include/`` or other ``lib/`` file would leave it unchanged. The build key therefore covers every file of the snapshot (text documentation excluded) by path and
    content, which includes the generated ``platformio.ini`` (repository configuration, platform pin, declared ``lib_deps``, the operator's definitions) and the public-key header, plus the
    environment and the sorted definitions and declared libraries stated again explicitly. The firmware fingerprint is untouched: the two values answer different questions."""
    h = hashlib.sha256(f"torqva-build-key-1|{env}\n".encode())
    for rel in sorted(snap["files"]):
        if not rel.endswith((".md", ".txt")):
            h.update(rel.encode("utf-8") + b"\0" + hashlib.sha256(snap["files"][rel]).digest())
    h.update(("\nflags:" + "\n".join(sorted(snap["flags"])) + "\ndeps:" + "\n".join(sorted(snap["deps"]))).encode("utf-8"))
    return h.hexdigest()


def _covered_by_fingerprint(path: str) -> bool:
    return path.startswith(("src/", "lib/torqva_core/"))


# GCC and the preprocessor print some errors without a column (``src/main.cpp:94: error: unterminated #elif``), the linker prints ``file:line: undefined reference to ...``
# and ``collect2: error: ld returned 1 exit status``. A parser that knew only the ``file:line:col:`` form showed a build that failed at the LINK step as two harmless library
# warnings (observed 10 Dec 2026: the owner saw only OneWire.cpp warnings next to BUILD_FAILED).
NOCOL_RE = re.compile(r"^(?P<file>(?:[A-Za-z]:)?[^\s:][^:]*):(?P<line>\d+):\s*(?P<severity>fatal error|error|warning|note):\s*(?P<message>.+)$")
LINK_RE = re.compile(r"^(?P<file>(?:[A-Za-z]:)?[^\s:][^:]*):(?P<line>\d+):\s*(?P<message>(?:undefined reference to|multiple definition of) .+)$")
LD_PREFIX_RE = re.compile(r"^.*/ld(?:\.exe)?:\s+(?=[^\s]*:\d+:)")
COLLECT2_RE = re.compile(r"^collect2(?:\.exe)?:\s*(?:fatal )?error:\s*(?P<message>.+)$")
ENTRY_POINTS = ("setup()", "loop()")


def diagnostic_origin(f: str) -> str:
    """``project`` (the operator's own sources), ``library`` (a declared dependency under .pio/libdeps) or ``framework`` (the Arduino core, the toolchain): a warning in a third-party
    library is not an error of the operator's code, and the panel says which one it is looking at."""
    g = f.replace("\\", "/")
    if "/.pio/libdeps/" in "/" + g or g.startswith(".pio/libdeps/"):
        return "library"
    if "/.platformio/" in g or g.startswith(".pio/") or "/.pio/" in g or "framework-arduino" in g or "toolchain-" in g:
        return "framework"
    return "project"


def parse_diagnostics(lines: List[str], project_dir: str = "") -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    pd = project_dir.replace("\\", "/").rstrip("/") + "/" if project_dir else ""
    seen = set()

    def add(f: str, line: int, col: int, severity: str, message: str) -> None:
        if pd and f.startswith(pd):
            f = f[len(pd):]
        f = f.replace("/workspace/", "")
        key = (f, line, severity, message)
        if key in seen:
            return
        seen.add(key)
        d: Dict[str, Any] = {"file": f, "line": line, "col": col, "severity": severity, "message": message, "origin": diagnostic_origin(f)}
        if any(f"`{e}'" in message or f"'{e}'" in message for e in ENTRY_POINTS) and "undefined reference" in message:
            d["hint"] = "The program has no setup() or loop(): src/main.cpp is probably incomplete (cut off while editing or saving). Compare it with the repository version before building again."
        out.append(d)
    for ln in lines:
        t = ln.strip().replace("\\", "/")
        m = DIAGNOSTIC_RE.match(t)
        if m:
            add(m.group("file"), int(m.group("line")), int(m.group("col")), m.group("severity"), m.group("message").strip())
            continue
        m = NOCOL_RE.match(t)
        if m:
            add(m.group("file"), int(m.group("line")), 1, m.group("severity"), m.group("message").strip())
            continue
        m = LINK_RE.match(LD_PREFIX_RE.sub("", t))          # the linker prefixes some lines with its own path: ".../ld.exe: C:/.../main.cpp:48: undefined reference to ..."
        if m:
            add(m.group("file"), int(m.group("line")), 1, "error", m.group("message").strip())
            continue
        m = COLLECT2_RE.match(t)
        if m:
            add("(linker)", 0, 1, "error", "linking failed: " + m.group("message").strip())
    out.sort(key=lambda d: 0 if d["severity"] in ("error", "fatal error") else 1 if d["severity"] == "warning" else 2)       # a flood of warnings never pushes an error past the cap
    return out[:100]


def first_error(diags: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The error to name in a failed build: the operator's own code first, then the rest; never a warning."""
    errs = [d for d in diags if d["severity"] in ("error", "fatal error")]
    for origin in ("project", "framework", "library"):
        for d in errs:
            if d.get("origin") == origin and d["file"] != "(linker)":
                return d
    return errs[0] if errs else None


def parse_memory(text: str) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    rm, fm = RAM_RE.search(text), FLASH_RE.search(text)
    if rm:
        out.update({"ram_pct": float(rm.group(1)), "ram_used_bytes": int(rm.group(2)), "ram_total_bytes": int(rm.group(3))})
    if fm:
        out.update({"flash_pct": float(fm.group(1)), "flash_used_bytes": int(fm.group(2)), "flash_total_bytes": int(fm.group(3))})
    return out


def build_environment(base: Optional[Dict[str, str]] = None, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """The environment of a build process: the host's, minus anything that looks like a credential (the signing key and passphrase first). A build never needs them."""
    env = dict(os.environ if base is None else base)
    for name in list(env):
        up = name.upper()
        if name in signing.SECRET_ENV_NAMES or any(w in up for w in ("PASSPHRASE", "PASSWORD", "SECRET", "TOKEN", "PRIVATE", "API_KEY", "SIGNING")) or up.startswith("TORQVA_"):
            env.pop(name, None)
    env.update({"PLATFORMIO_SETTING_ENABLE_TELEMETRY": "false", "PLATFORMIO_SETTING_CHECK_PLATFORMIO_INTERVAL": "9999", "PYTHONUTF8": "1", "NO_COLOR": "1"})
    env.update(extra or {})
    return env


def kill_tree(proc: "subprocess.Popen[Any]") -> None:
    """End the build and everything it started (scons, compilers). ``Popen.kill`` alone leaves the children running on Windows."""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, timeout=15)
        else:
            import signal
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except Exception:                                                              # noqa: BLE001 - last resort below
        pass
    try:
        proc.kill()
    except OSError:
        pass


class Builder:
    def __init__(self, fm: FirmwareManager, studio: Studio, jobs: JobBook, work_root: Path, experiment: Optional[Studio] = None,
                 popen: Callable[..., "subprocess.Popen[Any]"] = subprocess.Popen, runner: Callable[..., Any] = subprocess.run, wall: Callable[[], float] = time.time):
        self.fm, self.studio, self.jobs, self.experiment = fm, studio, jobs, experiment
        self.work_root = Path(work_root)
        self.work_root.mkdir(parents=True, exist_ok=True)
        self._popen, self._run, self.wall = popen, runner, wall
        self._slot = threading.Semaphore(1)                         # one compile at a time: the machine keeps its CPU for the live pages
        self._procs: Dict[str, Any] = {}
        self._cancel: set = set()
        self._threads: Dict[str, threading.Thread] = {}
        self._lock = threading.RLock()
        self._pio_cache: Tuple[float, Dict[str, Any]] = (0.0, {})
        self._docker_cache: Tuple[float, Dict[str, Any]] = (0.0, {})

    # ------------------------------------------------------------------ infrastructure facts
    def platformio(self) -> Dict[str, Any]:
        now = time.monotonic()
        if self._pio_cache[1] and now - self._pio_cache[0] < 60:
            return self._pio_cache[1]
        try:
            r = self._run([sys.executable, "-m", "platformio", "--version"], capture_output=True, text=True, timeout=30, env=build_environment())
            ok = r.returncode == 0
            info = {"available": ok, "version": (r.stdout or "").strip().replace("PlatformIO Core, version ", "") if ok else None,
                    "error": None if ok else ((r.stderr or r.stdout or "platformio failed").strip()[:200])}
        except (OSError, subprocess.TimeoutExpired) as e:
            info = {"available": False, "version": None, "error": f"PlatformIO Core is not available to the backend's Python ({type(e).__name__}): pip install platformio"}
        self._pio_cache = (now, info)
        return info

    def docker(self) -> Dict[str, Any]:
        now = time.monotonic()
        if self._docker_cache[1] and now - self._docker_cache[0] < 30:
            return self._docker_cache[1]
        info = self._docker_probe()
        self._docker_cache = (now, info)
        return info

    def _docker_probe(self) -> Dict[str, Any]:
        try:
            r = self._run(["docker", "info", "--format", "{{.ServerVersion}}"], capture_output=True, text=True, timeout=5)
            if r.returncode != 0:
                return {"available": False, "image": DOCKER_IMAGE, "image_ready": False, "error": ((r.stderr or r.stdout or "docker info failed").strip()[:200])}
            i = self._run(["docker", "image", "inspect", DOCKER_IMAGE, "--format", "{{.Id}}"], capture_output=True, text=True, timeout=5)
            return {"available": True, "image": DOCKER_IMAGE, "image_ready": i.returncode == 0, "error": None if i.returncode == 0 else f"image {DOCKER_IMAGE!r} is not built: docker build -t torqva-pio docker/torqva-pio"}
        except (OSError, subprocess.TimeoutExpired) as e:
            return {"available": False, "image": DOCKER_IMAGE, "image_ready": False, "error": f"Docker is not available ({type(e).__name__}): start Docker Desktop"}

    def status(self) -> Dict[str, Any]:
        return {"torqva": self.platformio(), "experiment": self.docker(), "environments": ENVIRONMENTS, "default_env": DEFAULT_ENV, "timeout_s": BUILD_TIMEOUT_S,
                "active": [self.jobs.public(j) for j in self.jobs.active({"build", "build_flash"})][:3]}

    # ------------------------------------------------------------------ choosing what to build
    def choose_environment(self, device: Dict[str, Any], installed_env: str = "") -> Tuple[str, str]:
        """(environment, why). The one the installed firmware was built with when that is known and still valid; otherwise by what the connection shows."""
        prof = device.get("profile") or ""
        if prof == "ota_led_bench":
            return "esp32s3_ota_led_v112", "the board reports the OTA LED bench profile"
        caps = device.get("capabilities") or {}
        known = ENVIRONMENTS.get(installed_env) if installed_env in ENVIRONMENTS and ENVIRONMENTS[installed_env]["kind"] == "motor" else None
        tr = device.get("transport") or {}
        wifi = bool(caps.get("wifi")) or tr.get("kind") == "wifi" or (known is None or known["wifi"])      # unknown: the rig default has the Wi-Fi link
        edge = caps.get("edge_ai")                                                                          # True only when the board has shown its model; None = not known (a board just restarted)
        if edge is None:
            edge = bool(known["edge_ai"]) if known is not None else False
        if known is not None and known["wifi"] == wifi and known["edge_ai"] == edge:
            return installed_env, "the environment the installed firmware was built with"
        uart = known["uart"] if known is not None else ENVIRONMENTS[DEFAULT_ENV]["uart"]
        for name, e in ENVIRONMENTS.items():
            if e["kind"] == "motor" and e["wifi"] == wifi and e["edge_ai"] == edge and e["uart"] == uart:
                if edge and tr.get("kind") == "wifi":
                    return name, "the board runs the on-device Edge AI model and is linked over Wi-Fi, so the build keeps both"
                if edge:
                    return name, "the board runs the on-device Edge AI model, so the build keeps it"
                if tr.get("kind") == "wifi":
                    return name, "the board is linked over Wi-Fi, so the image must keep the Wi-Fi link"
                return name, "the default for this rig"
        if edge:                                                                                           # no environment has the model without the Wi-Fi link: keep the model
            for name, e in ENVIRONMENTS.items():
                if e["kind"] == "motor" and e["edge_ai"] and e["uart"] == uart:
                    return name, "the board runs the on-device Edge AI model, so the build keeps it (the Edge AI environments also contain the Wi-Fi link)"
        return DEFAULT_ENV, "the default for this rig"

    @staticmethod
    def feature_loss(env: str, device: Dict[str, Any]) -> List[str]:
        """What the connected board has now that a build of ``env`` would not contain. Advisory: it is shown to the operator, it blocks nothing."""
        e = ENVIRONMENTS.get(env)
        caps = device.get("capabilities") or {}
        if e is None:
            return []
        lost: List[str] = []
        if caps.get("edge_ai") is True and not e["edge_ai"]:
            lost.append("the on-device Edge Neural AI model")
        if (caps.get("wifi") or (device.get("transport") or {}).get("kind") == "wifi") and not e["wifi"]:
            lost.append("the Wi-Fi link (and with it wireless OTA and gateway rediscovery)")
        if e["kind"] == "bench" and (device.get("profile") or "") != "ota_led_bench":
            lost.append("all motor-controller firmware (this is the LED-only bench image)")
        return lost

    def reusable_release(self, env: str, build_key: str, src_hash: Optional[str], snap: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """The stored release that IS this build, or None. Reuse needs the same environment, the same build key (every source file, the generated platformio.ini with its platform
        pin, declared libraries and definitions) and the artifact still on disk. A release stored before build keys existed has none: it is reused only when this build declares no
        libraries or definitions, changes nothing outside what the firmware fingerprint covers, and has the same fingerprint."""
        best: Optional[Dict[str, Any]] = None
        for rel in self.fm.store.releases.values():
            if rel.get("build_env") != env or not self.fm.store.image_path(rel["sha256"]).exists():
                continue
            if rel.get("build_key"):
                ok = rel["build_key"] == build_key
            else:
                ok = (src_hash is not None and rel.get("source_hash") == src_hash and not snap["flags"] and not snap["deps"] and all(_covered_by_fingerprint(c) for c in snap["changed"]))
            if ok and (best is None or (parse_version(rel["version"]) or ()) > (parse_version(best["version"]) or ())):
                best = rel
        return best

    def next_free_version(self, device_fw: str) -> str:
        """The next patch above every release and the version the board runs."""
        known = [r["version"] for r in self.fm.releases()] + ([device_fw] if device_fw else [])
        vers = [v for v in known if isinstance(v, str) and parse_version(v)] or ["3.3.2"]
        best = max(vers, key=lambda s: parse_version(s) or (0, 0, 0, 0, ""))
        maj, mnr, pat, _, _ = parse_version(best) or (3, 3, 2, 1, "")
        return f"{maj}.{mnr}.{pat + 1}"

    def _duplicate_version(self, version: str) -> BuildError:
        taken = next((r for r in self.fm.store.releases.values() if r["version"] == version), None)
        return BuildError("DUPLICATE_VERSION", f"version {version} already exists as an immutable release ({(taken or {}).get('id', '?')}, environment {(taken or {}).get('build_env') or 'unknown'}) "
                                               f"and this source differs from it: a release is never overwritten. Build the next version ({self.next_free_version(self.fm.device().get('firmware') or '')}) instead.", 409)

    def choose_version(self, env: str, requested: str, build_key: str, src_hash: Optional[str], snap: Dict[str, Any], device_fw: str) -> Tuple[str, Optional[Dict[str, Any]]]:
        """(version, release to reuse). An explicit version is honoured, or refused with DUPLICATE_VERSION when a different build already holds it; without one, the same build is
        reused as the release it already is, otherwise the next patch above everything known. A reuse never changes a released version."""
        existing = self.reusable_release(env, build_key, src_hash, snap)
        if requested:
            if existing is not None and existing["version"] == requested:
                return requested, existing
            if any(r["version"] == requested for r in self.fm.store.releases.values()):
                raise self._duplicate_version(requested)
            return requested, None
        if existing is not None:
            return existing["version"], existing
        return self.next_free_version(device_fw), None

    # ------------------------------------------------------------------ the job
    def start(self, user: str, *, project: str = "torqva", env: str = "", version: str = "", register: bool = True, kind: str = "build", extra: Optional[Dict[str, Any]] = None,
              run_after: Optional[Callable[[Dict[str, Any]], None]] = None, job: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Queue a build and return its job at once. An identical request (same source, same environment) that is still running returns that job instead of starting another."""
        if project not in ("torqva", "experiment"):
            raise BuildError("BAD_PROJECT", "project must be torqva or experiment")
        studio = self.studio if project == "torqva" else self.experiment
        if studio is None:
            raise BuildError("NO_EXPERIMENT_PROJECT", "the experiment project is not available", 404)
        env = env or (DEFAULT_ENV if project == "torqva" else "experiment_s3")
        if project == "torqva" and env not in ENVIRONMENTS:
            raise BuildError("BAD_ENVIRONMENT", f"unknown environment {env!r}")
        if not re.fullmatch(r"[A-Za-z0-9_]{1,40}", env):                 # the experiment project's environment name is placed in a shell command inside the build image and in a path
            raise BuildError("BAD_ENVIRONMENT", f"{env!r} is not a PlatformIO environment name (letters, digits and underscores only)")
        if version and parse_version(version) is None:
            raise BuildError("BAD_VERSION", f"{version!r} is not MAJOR.MINOR.PATCH")
        try:
            snap = studio.snapshot()
        except StudioError as e:
            raise BuildError(e.code, e.detail, e.status) from e
        key = hashlib.sha256(f"{project}|{env}|{version}|{snap['overlay']}|{snap['revision']}".encode()).hexdigest()[:16]
        build_key = compute_build_key(snap, env)
        with self._lock:
            try:
                for j in self.jobs.active({"build", "build_flash"}):
                    if j is job:
                        continue
                    if j.get("_key") == key:
                        out = self.jobs.public(j)
                        out["duplicate"] = True
                        raise _Duplicate(out)
                    raise BuildError("BUSY", f"a build is already running (job {j['id']}, {j.get('env')}): only one compile runs at a time; wait for it to finish or cancel it", 409)
                if project == "torqva" and version:                    # a taken version is refused now, not after minutes of compiling (a release this source would reuse is not "taken")
                    taken = next((r for r in self.fm.store.releases.values() if r["version"] == version), None)
                    if taken is not None and (taken.get("build_env") != env or (taken.get("build_key") and taken["build_key"] != build_key)):
                        raise self._duplicate_version(version)
            except _Duplicate as d:
                if job is not None:
                    self.jobs.stage(job, "FAILED", "the same build is already running", error="BUSY: the same build is already running")
                return d.job
            except BuildError as e:
                if job is not None:
                    self.jobs.log(job, f"[error] {e.code}: {e.detail}")
                    self.jobs.stage(job, "FAILED", e.detail, error=f"{e.code}: {e.detail}")
                raise
            fields = {"project": project, "env": env, "version": version or None, "revision": snap["revision"], "register": register, "build_key": build_key, **(extra or {})}
            if job is None:
                job = self.jobs.create(kind, user, **fields)
            else:
                self.jobs.update(job, **fields)             # a Build & Flash job is created by the caller and carries the build stages too
            job["_key"] = key
            t = threading.Thread(target=self._guard, args=(job, snap, run_after), daemon=True, name=f"torqva-build-{job['id']}")
            self._threads[job["id"]] = t
            t.start()
        return self.jobs.public(job)

    def cancel(self, job_id: str) -> Dict[str, Any]:
        job = self.jobs.get(job_id)
        if job is None:
            raise BuildError("UNKNOWN_JOB", "no such job", 404)
        if job["state"] not in ("QUEUED", "SAVING", "COMPILING"):
            raise BuildError("NOT_CANCELLABLE", f"the build is {job['state']}: only a queued or compiling build can be cancelled", 409)
        with self._lock:
            self._cancel.add(job_id)
            proc = self._procs.get(job_id)
        if proc is not None:
            kill_tree(proc)
        self.jobs.log(job, "[torqva] cancellation requested")
        return self.jobs.public(job)

    def wait(self, job_id: str, timeout: float = 600) -> Dict[str, Any]:
        t = self._threads.get(job_id)
        if t is not None:
            t.join(timeout)
        return self.jobs.public(self.jobs.get(job_id) or {})

    def _guard(self, job: Dict[str, Any], snap: Dict[str, Any], run_after: Optional[Callable[[Dict[str, Any]], None]]) -> None:
        try:
            self._run_build(job, snap)
        except BuildError as e:
            self.jobs.log(job, f"[error] {e.code}: {e.detail}")
            self.jobs.stage(job, "CANCELLED" if e.code == "CANCELLED" else "FAILED", e.detail, error=f"{e.code}: {e.detail}")
        except Exception as e:                                                      # noqa: BLE001 - a worker must always end the job it owns
            self.jobs.log(job, f"[error] INTERNAL: {type(e).__name__}: {e}")
            self.jobs.stage(job, "FAILED", f"internal error: {type(e).__name__}", error=f"INTERNAL: {type(e).__name__}: {e}")
        finally:
            with self._lock:
                self._procs.pop(job["id"], None)
                self._cancel.discard(job["id"])
        if run_after is not None:
            try:
                run_after(self.jobs.public(job))
            except Exception as e:                                                  # noqa: BLE001
                self.jobs.log(job, f"[error] follow-up failed: {type(e).__name__}: {e}")

    # ------------------------------------------------------------------ TORQVA project build
    def _check_cancel(self, job: Dict[str, Any]) -> None:
        if job["id"] in self._cancel:
            raise BuildError("CANCELLED", "cancelled by the operator")

    def _run_build(self, job: Dict[str, Any], snap: Dict[str, Any]) -> None:
        if job["project"] == "experiment":
            return self._run_experiment(job, snap)
        env = job["env"]
        pio = self.platformio()
        if not pio["available"]:
            raise BuildError("NO_PLATFORMIO", f"PlatformIO Core is not available: {pio.get('error')}", 503)
        self.jobs.stage(job, "QUEUED", "waiting for the build worker")
        with self._slot:
            self._check_cancel(job)
            t0 = time.monotonic()
            self.jobs.stage(job, "SAVING", f"taking an immutable snapshot of workspace revision {snap['revision']} ({len(snap['changed'])} changed file(s))")
            proj = self.work_root / env / "project"
            written, removed = Studio.materialise(proj, snap)
            check = Studio.verify_workspace(proj, snap, self.studio.repo)           # read back from disk: what is there is what will be compiled
            stored, workspace = snap.get("stored") or {}, check["workspace"]
            snapshot_rec = {"revision": snap["revision"], "overlay": snap["overlay"], "changed": snap["changed"], "deps": snap["deps"], "flags": snap["flags"],
                            "files_written": written, "files_removed": removed, "files": stored, "workspace": workspace}
            self.jobs.update(job, snapshot=snapshot_rec)
            bad = list(check["problems"]) + [f"{k}: saved as {stored[k]} but the workspace file is {workspace.get(k)}" for k in stored if workspace.get(k) != stored[k]]
            if bad:
                raise BuildError("WORKSPACE_MISMATCH", "the build workspace does not hold exactly the saved source, nothing was compiled: " + "; ".join(bad[:6]), 500)
            src_hash = compute_src_hash(proj)
            build_key = job.get("build_key") or compute_build_key(snap, env)
            dev = self.fm.device()
            version, existing = self.choose_version(env, job.get("version") or "", build_key, src_hash, snap, dev.get("firmware") or "")
            self.jobs.update(job, source_hash=src_hash, version=version, build_key=build_key)
            if existing is not None:
                # The identical build (source, environment, definitions, libraries, platformio.ini) was built before: that release IS this build. Nothing is compiled again.
                self.jobs.log(job, f"[torqva] build {build_key[:12]} (source {src_hash}) was already built as release {existing['version']} ({existing['id']}); reusing it")
                return self._finish_build(job, self.fm.store.read_image(existing), existing["version"], reused=existing, mem={}, diags=[], t0=t0, snap=snap)
            self._check_cancel(job)
            self.jobs.stage(job, "COMPILING", f"PlatformIO {pio['version']} · {env} · version {version}")
            flags = " ".join([f'-DTORQVA_FW_VERSION=\\"{version}\\"'] + snap["flags"])
            cmd = [sys.executable, "-m", "platformio", "run", "-e", env, "-d", str(proj), "-j", str(max(1, (os.cpu_count() or 2) // 2))]
            bin_path = proj / ".pio" / "build" / env / "firmware.bin"
            try:
                if bin_path.exists():
                    bin_path.unlink()                           # a stale image from an earlier build must never be mistaken for this one
            except OSError as e:
                raise BuildError("STALE_IMAGE", f"the previous firmware.bin could not be removed ({e}); it would be indistinguishable from a new one: close what holds it and build again", 500) from e
            try:
                lines = self._stream(job, cmd, build_environment(extra={"PLATFORMIO_BUILD_FLAGS": flags}), cwd=proj)
            except BuildError as e:
                if e.code in ("CANCELLED", "BUILD_TIMEOUT"):
                    self._discard_objects(job, proj / ".pio" / "build" / env)
                raise
            diags = parse_diagnostics(lines, str(proj))
            mem = parse_memory("\n".join(lines))
            self.jobs.update(job, diagnostics=diags, memory=mem)
            if not bin_path.exists() or bin_path.stat().st_mtime < self.wall() - (time.monotonic() - t0) - 5:
                raise BuildError("BUILD_FAILED", f"PlatformIO did not produce a new firmware.bin ({sum(1 for d in diags if d['severity'] in ('error', 'fatal error'))} compiler error(s))")
            data = bin_path.read_bytes()
        return self._finish_build(job, data, version, reused=None, mem=mem, diags=diags, t0=t0, snap=snap)

    def _discard_objects(self, job: Dict[str, Any], build_dir: Path) -> None:
        """A build that was killed can leave a half-written object file that the build system's records still call up to date. Its object folder is removed so the next build
        recompiles from the sources; downloaded libraries (.pio/libdeps) and the PlatformIO package cache are kept."""
        for attempt in range(5):
            try:
                shutil.rmtree(build_dir)
                break
            except FileNotFoundError:
                break
            except OSError:
                time.sleep(0.5 * (attempt + 1))                 # the killed compiler may still hold a file for a moment on Windows
        if build_dir.exists():
            self.jobs.log(job, f"[torqva] warning: {build_dir} could not be removed after the build was stopped; the next build may need a clean (delete the folder)")
        else:
            self.jobs.log(job, "[torqva] the stopped build's object files were removed so the next build starts from a consistent state")

    def _stream(self, job: Dict[str, Any], cmd: List[str], env: Dict[str, str], cwd: Path) -> List[str]:
        """Run the build process, keep its output, enforce the timeout from a watchdog (a silent, hung build also ends) and honour cancellation."""
        kw: Dict[str, Any] = {"stdout": subprocess.PIPE, "stderr": subprocess.STDOUT, "text": True, "bufsize": 1, "env": env, "cwd": str(cwd), "errors": "replace"}
        if os.name == "nt":
            kw["creationflags"] = 0x00004000 | 0x00000200            # BELOW_NORMAL_PRIORITY_CLASS | CREATE_NEW_PROCESS_GROUP
        else:
            kw["start_new_session"] = True
            kw["preexec_fn"] = lambda: os.nice(10)
        proc = self._popen(cmd, **kw)
        with self._lock:
            self._procs[job["id"]] = proc
            cancelled_early = job["id"] in self._cancel
        if cancelled_early:                                          # a cancel that arrived before the process was registered had nothing to kill
            kill_tree(proc)
        timed_out = threading.Event()

        def watchdog() -> None:
            timed_out.set()
            kill_tree(proc)
        timer = threading.Timer(BUILD_TIMEOUT_S, watchdog)
        timer.daemon = True
        timer.start()
        lines: List[str] = []
        try:
            assert proc.stdout is not None
            for raw in proc.stdout:
                ln = raw.rstrip("\r\n")
                lines.append(ln)
                self.jobs.append_full_log(job["id"], ln + "\n")
                self.jobs.log(job, ln)
                self._progress_hint(job, ln)
            proc.wait(timeout=30)
        finally:
            timer.cancel()
        if timed_out.is_set():
            raise BuildError("BUILD_TIMEOUT", f"the build exceeded {BUILD_TIMEOUT_S} s and was stopped")
        self._check_cancel(job)
        if proc.returncode != 0:
            diags = parse_diagnostics(lines, str(cwd))
            err = first_error(diags)
            self.jobs.update(job, diagnostics=diags, memory=parse_memory("\n".join(lines)))
            raise BuildError("BUILD_FAILED", f"PlatformIO exited with code {proc.returncode}" + (f": {err['file']}:{err['line']}: {err['message']}" + (f" ({err['hint']})" if err.get("hint") else "") if err
                                                                                                    else " (no compiler error line was recognised; the Output panel has the complete log)"))
        return lines

    @staticmethod
    def _progress_hint(job: Dict[str, Any], line: str) -> None:
        """The build's own phase from its output. No percentage is invented: PlatformIO does not report one."""
        for marker, text in (("Linking ", "linking"), ("Retrieving maximum program size", "checking the size"), ("Building .pio", "creating the image"), ("Checking size", "checking the size"),
                             ("Library Manager: Installing", "installing a declared library")):
            if marker in line:
                job["detail"] = f"{text}"
                return
        if line.startswith("Compiling "):
            job["compiled_files"] = job.get("compiled_files", 0) + 1       # a count of what PlatformIO printed, never a percentage: it does not know the total
            job["detail"] = f"compiling ({job['compiled_files']} files so far)"

    def _finish_build(self, job: Dict[str, Any], data: bytes, version: str, *, reused: Optional[Dict[str, Any]], mem: Dict[str, Any], diags: List[Dict[str, Any]],
                      t0: float, snap: Dict[str, Any]) -> None:
        try:
            ident = firmware_identity(data)
            info = parse_esp_image(data)
        except FirmwareError as e:
            raise BuildError("BAD_IMAGE", f"the build produced something that is not an ESP application image: {e.detail}") from e
        if ident["ver"] != version:
            raise BuildError("VERSION_MISMATCH", f"the image carries version {ident['ver']!r}, not the requested {version!r}")
        want = job["source_hash"].encode("ascii")
        if want not in data:
            raise BuildError("SOURCE_MISMATCH", "the produced image does not carry the fingerprint of the source that was built: it is not used")
        sha = hashlib.sha256(data).hexdigest()
        self.jobs.update(job, artifact={"sha256": sha, "size": len(data), "version": version, "chip_id": info["chip_id"], "profile": ident.get("prof", "")},
                         built_in_s=round(time.monotonic() - t0, 1))
        sign_state: Dict[str, Any] = {"state": "REUSED", "detail": "this exact image was signed when it was first built"}
        sig = reused.get("signature", "") if reused else ""
        if not sig:
            self.jobs.stage(job, "SIGNING", "signing on the backend host, outside the build")
            res = signing.sign_image(version, data, self.fm.verifier.fingerprint)
            sig, sign_state = res["signature"], {"state": res["state"], "detail": res["detail"]}
        self.jobs.update(job, signing=sign_state)
        if not job.get("register", True):
            self.jobs.stage(job, "BUILT", "built; not stored as a release")
            return
        self.jobs.stage(job, "VERIFYING", "validating the image and storing it as an immutable release")
        prov = {"source_hash": job["source_hash"], "build_env": job["env"], "workspace_revision": snap["revision"], "built_at": self.wall(), "built_by": job["requested_by"],
                "project": job["project"], "overlay": snap["overlay"], "changed_files": snap["changed"][:40], "build_seconds": job.get("built_in_s"),
                "signing": sign_state["state"], "flags": snap["flags"], "deps": snap["deps"], "build_key": job.get("build_key"), "source": "built"}
        try:
            rel = self.fm.upload(data, sig, job["requested_by"], version, f"Built from workspace revision {snap['revision']} ({job['env']})", "", f"torqva-{version}-{job['env']}.bin", provenance=prov)
        except FirmwareError as e:
            raise BuildError(e.code, e.detail, e.status) from e
        self.jobs.update(job, release=self._brief(rel))
        if job["kind"] == "build":
            self.jobs.stage(job, "BUILT", ("built and signed" if rel.get("deployable") else f"built; not deployable ({self._why_not(rel)})"))

    @staticmethod
    def _brief(rel: Dict[str, Any]) -> Dict[str, Any]:
        return {k: rel.get(k) for k in ("id", "version", "sha256", "size", "deployable", "status", "profile", "checks", "source_hash", "build_env")}

    @staticmethod
    def _why_not(rel: Dict[str, Any]) -> str:
        bad = [f"{k}: {v['detail']}" for k, v in (rel.get("checks") or {}).items() if v.get("status") != "VERIFIED"]
        return "; ".join(bad) or "a validation check did not pass"

    # ------------------------------------------------------------------ experiment project (Docker only)
    def _run_experiment(self, job: Dict[str, Any], snap: Dict[str, Any]) -> None:
        dk = self.docker()
        if not (dk["available"] and dk["image_ready"]):
            raise BuildError("NO_DOCKER", f"experiment projects are compiled only in the isolated build image, which is not ready: {dk['error']}", 503)
        self.jobs.stage(job, "QUEUED", "waiting for the build worker")
        with self._slot:
            self._check_cancel(job)
            t0 = time.monotonic()
            self.jobs.stage(job, "SAVING", f"snapshot of experiment revision {snap['revision']}")
            proj = self.work_root / "experiment" / job["id"]
            try:
                Studio.materialise(proj, snap)
                self.jobs.stage(job, "COMPILING", f"isolated build image {DOCKER_IMAGE} (no network, read-only root, limited memory and processes)")
                name = f"torqva-build-{job['id']}"
                cmd = ["docker", "run", "--rm", "--name", name, "--network", "none", "--read-only", "--tmpfs", "/tmp:rw,exec,nosuid,size=512m", "--cap-drop", "ALL",
                       "--security-opt", "no-new-privileges", "--memory", "2g", "--cpus", "2", "--pids-limit", "256", "-e", "PLATFORMIO_CORE_DIR=/tmp/pio",
                       "-e", "PLATFORMIO_SETTING_ENABLE_TELEMETRY=false", "-e", "HOME=/tmp", "-v", f"{proj}:/workspace:rw", DOCKER_IMAGE,
                       "sh", "-c", f"mkdir -p /tmp/pio && ln -sfn /opt/pio/platforms /opt/pio/packages /tmp/pio/ && exec pio run -e {job['env']}"]
                try:
                    lines = self._stream(job, cmd, build_environment(), cwd=proj)
                except BuildError:
                    self._run(["docker", "rm", "-f", name], capture_output=True, timeout=30)       # the container outlives a killed client
                    raise
                out = proj / ".pio" / "build" / job["env"] / "firmware.bin"
                if not out.exists():
                    raise BuildError("NO_BINARY", "the build finished without a firmware.bin")
                data = out.read_bytes()
                art = self.work_root / "experiment_artifacts"
                art.mkdir(parents=True, exist_ok=True)
                sha = hashlib.sha256(data).hexdigest()
                (art / f"{sha}.bin").write_bytes(data)
                self.jobs.update(job, diagnostics=parse_diagnostics(lines), memory=parse_memory("\n".join(lines)), built_in_s=round(time.monotonic() - t0, 1),
                                 artifact={"sha256": sha, "size": len(data), "version": "", "deployable": False,
                                           "note": "an experiment image is never stored as a release and never deployed to the rig; flash it to a separate bench board"})
                self.jobs.stage(job, "BUILT", "built in isolation (build only)")
            finally:
                shutil.rmtree(proj, ignore_errors=True)
