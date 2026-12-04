"""One flashing workflow for the Firmware Manager: update from a file, Build & Flash, and restore. It reuses the infrastructure that already exists and adds none:

* the deployment itself is ``FirmwareManager.deploy`` (authenticated request on the live session, device-side checks, HTTPS download, bootloader rollback);
* the USB path writes the application image with esptool on the port the Device Bridge already owns (the bridge lets go of it, the auto-connector is paused, both come
  back afterwards), changes nothing outside the application slot, and never erases NVS;
* ``DEVICE_OPERATIONS`` is the one lock for every operation that touches the board. A flash that finds it busy (for example a Wi-Fi network switch) WAITS, visibly and for
  a bounded time, and then re-checks everything before it starts: the same board, the same artifact, an up-to-date eligibility. An old request never runs late.

Success is never assumed from a transfer. A job is DONE only after the board has reconnected, re-proven its identity with the per-device key, and reported the expected
firmware version (and, when the source is known, the source fingerprint of that build). A new image that rolled itself back is ROLLED_BACK, not failed; a board that has
not reported yet is VERIFICATION_PENDING, not failed and not successful. Nothing here starts or commands the motor, and no queued command is ever replayed.
"""
from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from torqva.device.operation_lock import DEVICE_OPERATIONS, OperationBusy
from torqva.models.schemas import Role

from .builder import Builder, BuildError
from .firmware import PROFILES, TERMINAL as DEPLOY_TERMINAL, FirmwareError, FirmwareManager, version_compare
from .jobs import JobBook, TERMINAL_STATES

WAIT_FOR_BOARD_S = 180.0              # how long a flash waits for another board operation (a network switch) to finish before the request expires
STALE_REQUEST_S = 900.0              # a request older than this is never executed late
FRESH_IDENTITY_S = 20.0              # after the version matches: how long to wait for an identity frame (source fingerprint) newer than the install
RECONNECT_S = 150.0                  # after a USB flash or a slot switch: how long the board has to come back before the result is "verification pending"
SUPPLY_ABSENT_V = 1.0                # the firmware's own threshold (kSupplyPresentV) for "the motor supply is present"
ESPTOOL_BAUD = "460800"
APP_OFFSET = "0x10000"               # ota_0 of default_8MB.csv
OTADATA = ("0xe000", "0x2000")       # the boot-selection data; NVS (0x9000..0xDFFF) is never touched


class FlashError(Exception):
    def __init__(self, code: str, detail: str, status: int = 409):
        super().__init__(detail)
        self.code, self.detail, self.status = code, detail, status


class FlashService:
    def __init__(self, fm: FirmwareManager, builder: Builder, jobs: JobBook, *, bridge: Any = None, notify: Optional[Callable[[str, Optional[str], str], None]] = None,
                 popen: Callable[..., Any] = subprocess.Popen, sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
                 wall: Callable[[], float] = time.time, esptool_available: Optional[Callable[[], bool]] = None,
                 reconnect: Optional[Callable[[str], None]] = None):
        self.fm, self.builder, self.jobs, self.bridge = fm, builder, jobs, bridge
        self._notify = notify
        self._popen, self._sleep, self._clock, self.wall = popen, sleep, clock, wall
        self._esptool = esptool_available or (lambda: importlib.util.find_spec("esptool") is not None)
        self._reconnect = reconnect                      # opens the board's USB port through the Hardware Manager's own connect path (used after a USB flash)
        self._lock = threading.RLock()
        self._threads: Dict[str, threading.Thread] = {}
        self._stopping = threading.Event()

    # ------------------------------------------------------------------ what can be done now
    def device(self) -> Dict[str, Any]:
        return self.fm.device()

    def machine_gate(self, d: Optional[Dict[str, Any]] = None) -> List[str]:
        """The measured conditions a USB flash needs (the same facts the firmware checks before an OTA): drive idle, no latched trip, shaft still, motor supply absent. An
        unavailable reading is never taken as safe."""
        d = d if d is not None else self.device()
        why: List[str] = []
        if d.get("drive") != "IDLE":
            why.append("the motor drive is not confirmed idle")
        if d.get("safety_state") == "EMERGENCY_STOP":
            why.append("a safety trip is latched")
        rpm, volt = (d.get("readings") or {}).get("rpm") or {}, (d.get("readings") or {}).get("voltage") or {}
        if not rpm.get("valid"):
            why.append("the shaft speed is not measured (an unavailable reading is not taken as zero)")
        elif (rpm.get("value") or 0) > 0:
            why.append("the shaft is turning")
        if not volt.get("valid"):
            why.append("the motor supply voltage is not measured")
        elif (volt.get("value") or 0) >= SUPPLY_ABSENT_V:
            why.append(f"the motor supply is present ({volt['value']:.1f} V): disconnect it")
        return why

    def usb_status(self, d: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        d = d if d is not None else self.device()
        tr = d.get("transport") or {}
        port = tr.get("port") if tr.get("kind") == "usb" else None
        if not self._esptool():
            return {"available": False, "port": port, "why": "esptool is not installed in the backend's Python environment (pip install esptool)"}
        if not (d["connected"] and d["handshake"] and d["session_active"]):
            return {"available": False, "port": port, "why": "no authenticated device is connected"}
        if not port or not re.fullmatch(r"(?i)COM\d{1,4}|/dev/(ttyUSB|ttyACM)\d+", port):
            return {"available": False, "port": port, "why": "the board is not connected over a USB serial port owned by the Hardware Manager"}
        return {"available": True, "port": port, "why": ""}

    def methods(self, rec: Optional[Dict[str, Any]] = None, allow_rollback: bool = False, reinstall: bool = False, d: Optional[Dict[str, Any]] = None,
                device_id: str = "") -> Dict[str, Any]:
        """Which deployment methods can be used now and which is recommended (Wi-Fi OTA when the board supports it: it keeps the old image for rollback and verifies the
        signature on the board; USB otherwise)."""
        d = d if d is not None else self.device()
        ota_why = self.fm.eligibility(rec, device_id or d.get("device_id") or "", allow_rollback=allow_rollback, allow_reinstall=reinstall, device=d)
        usb = self.usb_status(d)
        usb_why = [usb["why"]] if not usb["available"] else self.machine_gate(d)
        if device_id and d.get("device_id") != device_id and usb["available"]:
            usb_why.append(f"the connected device is {d.get('device_id')!r}, not {device_id!r}")
        if rec is not None and usb["available"]:
            if not rec.get("deployable"):
                usb_why.append("the release did not pass every validation check")
            if (rec.get("profile") or "") != (d.get("profile") or ""):
                usb_why.append("the release is for a different firmware profile than the board runs")
            c = version_compare(rec["version"], d.get("firmware") or "") if d.get("firmware") else None
            if c is not None and c <= 0 and not (allow_rollback or reinstall):
                usb_why.append(f"{rec['version']} is not newer than the installed {d.get('firmware')}")
        out = {"ota": {"available": not ota_why, "why": ota_why}, "usb": {"available": not usb_why and usb["available"], "why": usb_why, "port": usb.get("port")}}
        out["recommended"] = "ota" if out["ota"]["available"] else ("usb" if out["usb"]["available"] else None)
        return out

    # ------------------------------------------------------------------ starting jobs
    def _active(self) -> Optional[Dict[str, Any]]:
        for j in self.jobs.active({"flash", "build_flash", "restore"}):
            return j
        return None

    def start_flash(self, user: str, release_id: str, method: str = "auto", device_id: str = "", *, kind: str = "flash", restore: bool = False, reinstall: bool = False) -> Dict[str, Any]:
        rec = self.fm.release(release_id)
        d = self.device()
        device_id = device_id or d.get("device_id") or ""
        if not device_id:
            raise FlashError("NO_DEVICE", "no device is connected: connect the board in the Hardware Manager first")
        with self._lock:
            act = self._active()
            if act is not None:
                if act.get("release_id") == release_id and act.get("device_id") == device_id and act.get("method_requested") == method and act["kind"] == kind:
                    out = self.jobs.public(act)
                    out["duplicate"] = True                      # the same request again (a double click, a second tab): the running job, not a second flash
                    return out
                raise FlashError("BUSY", f"a firmware operation is already running ({act['kind']} {act['id']}); wait for it to finish")
            self._preflight(rec, d, device_id, method, restore, reinstall)
            job = self.jobs.create(kind, user, release_id=release_id, version=rec["version"], device_id=device_id, method_requested=method, method=None, restore=restore,
                                   reinstall=reinstall, source_hash=rec.get("source_hash"), env=rec.get("build_env"), from_version=d.get("firmware"),
                                   from_source_hash=(d.get("build") or {}).get("src"))
            self.jobs.stage(job, "VERIFYING", "checking the image, the device and the way to reach it")
            self._spawn(job, lambda: self._flash(job))
            return self.jobs.public(job)

    def _preflight(self, rec: Optional[Dict[str, Any]], d: Dict[str, Any], device_id: str, method: str, restore: bool, reinstall: bool) -> str:
        """The synchronous answer: a request that cannot work now is refused at once with the reasons, before any job exists. Another board operation that is merely running
        (a network switch, another flash) is not a reason: the job waits for it. Returns the method the job will use."""
        m = self.methods(rec, allow_rollback=restore or reinstall, d=d, device_id=device_id)
        busy_only = lambda why: bool(why) and all("another deployment is in progress" in w for w in why)
        chosen = m["recommended"] if method == "auto" else method
        if method == "auto" and chosen is None and busy_only(m["ota"]["why"]):
            chosen = "ota"
        if chosen not in ("ota", "usb"):
            why = list(dict.fromkeys(m["ota"]["why"] + m["usb"]["why"])) or ["no way to reach the board is available"]
            raise FlashError("NOT_ELIGIBLE", "; ".join(why))
        if not m[chosen]["available"] and not (chosen == "ota" and busy_only(m["ota"]["why"])):
            raise FlashError("NOT_ELIGIBLE", "; ".join(m[chosen]["why"]) or f"{chosen.upper()} is not available")
        return chosen

    def start_build_flash(self, user: str, env: str = "", method: str = "auto", device_id: str = "") -> Dict[str, Any]:
        d = self.device()
        device_id = device_id or d.get("device_id") or ""
        if not device_id:
            raise FlashError("NO_DEVICE", "no device is connected: connect the board in the Hardware Manager first")
        with self._lock:
            act = self._active()
            if act is not None:
                if act["kind"] == "build_flash" and act.get("device_id") == device_id and act.get("method_requested") == method:
                    out = self.jobs.public(act)
                    out["duplicate"] = True
                    return out
                raise FlashError("BUSY", f"a firmware operation is already running ({act['kind']} {act['id']}); wait for it to finish")
            self._preflight(None, d, device_id, method, False, False)           # a wrong device, a running drive or no session is refused before a minute of compiling
            if not env:
                env, why = self.builder.choose_environment(d, self._installed_env())
            else:
                why = "chosen by the operator"
            job = self.jobs.create("build_flash", user, device_id=device_id, method_requested=method, method=None, from_version=d.get("firmware"),
                                   from_source_hash=(d.get("build") or {}).get("src"), env_reason=why)
            self.jobs.stage(job, "SAVING", "saving and snapshotting the source")
            started = self.builder.start(user, project="torqva", env=env, register=True, kind="build_flash", job=job, run_after=lambda j: self._after_build(job))
            if started.get("duplicate"):
                raise FlashError("BUSY", "the same build is already running")
            return self.jobs.public(job)

    def _after_build(self, job: Dict[str, Any]) -> None:
        """Runs after the build worker is done. Only a fully verified, signed image of THIS build proceeds; a failed build never leads to flashing anything older."""
        if job["state"] in TERMINAL_STATES:
            return
        rel = job.get("release")
        if not rel or not rel.get("id"):
            return self.jobs.stage(job, "FAILED", "the build produced no release", error="NO_RELEASE")
        if not rel.get("deployable"):
            checks = rel.get("checks") or {}
            sig = (checks.get("signature") or {}).get("detail", "")
            sg = job.get("signing") or {}
            why = sg.get("detail") if sg.get("state") not in (None, "READY", "REUSED") else sig
            detail = f"the image was built but cannot be installed: {why or 'a validation check failed'}"
            return self.jobs.stage(job, "FAILED", detail, error=f"NOT_DEPLOYABLE: {detail}")
        self.jobs.update(job, release_id=rel["id"])
        built_src = self.fm.release(rel["id"])
        cmp = version_compare(built_src["version"], self.device().get("firmware") or "") if self.device().get("firmware") else None
        # The operator asked for exactly this source, so an equal version is a reinstall and an earlier one (an older build of this very source) an intentional downgrade:
        # both go through the same checks, and the downgrade carries the rollback flag the board requires.
        job["reinstall"] = cmp is not None and cmp == 0
        job["restore"] = cmp is not None and cmp < 0
        self.jobs.update(job, flash_started_at=self.wall())
        self._flash(job)

    def start_restore(self, user: str, release_id: str, device_id: str = "") -> Dict[str, Any]:
        """Restore a previously installed, verified release. Switching to the other bootloader slot is used when that slot still holds exactly this release (a rollback the
        bootloader supports); otherwise the stored artifact is reinstalled through the normal verified path. The page says which one it will do."""
        plan = self.restore_plan(release_id)
        if not plan["available"]:
            raise FlashError("NOT_RESTORABLE", "; ".join(plan["why"]) or "this release cannot be restored")
        if plan["kind"] == "slot":
            d = self.device()
            device_id = device_id or d.get("device_id") or ""
            with self._lock:
                act = self._active()
                if act is not None:
                    if act["kind"] == "restore" and act.get("release_id") == release_id:
                        out = self.jobs.public(act)
                        out["duplicate"] = True
                        return out
                    raise FlashError("BUSY", f"a firmware operation is already running ({act['kind']} {act['id']}); wait for it to finish")
                rec = self.fm.release(release_id)
                job = self.jobs.create("restore", user, release_id=release_id, version=rec["version"], device_id=device_id, method="slot", method_requested="slot", restore=True,
                                       source_hash=rec.get("source_hash"), env=rec.get("build_env"), from_version=d.get("firmware"),
                                       from_source_hash=(d.get("build") or {}).get("src"))
                self.jobs.stage(job, "VERIFYING", "checking that the board's other slot holds this release")
                self._spawn(job, lambda: self._slot_restore(job, user))
                return self.jobs.public(job)
        return self.start_flash(user, release_id, "auto", device_id, kind="restore", restore=True)

    def restore_plan(self, release_id: str, d: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        rec = self.fm.release(release_id)
        d = d if d is not None else self.device()
        why: List[str] = []
        if not rec.get("deployable"):
            why.append("the release did not pass every validation check, so it is not restored")
        if (rec.get("profile") or "") != (d.get("profile") or "") and d.get("connected"):
            why.append(f"it is {PROFILES.get(rec.get('profile') or '', 'another')} firmware but the board runs {PROFILES.get(d.get('profile') or '', 'another')} firmware")
        if d.get("firmware") == rec["version"]:
            why.append("this release is already installed")
        if not d["connected"]:
            why.append("no device is connected")
        slot = self._previous_slot_release(d)
        kind = "slot" if slot == release_id and (d.get("ota") or {}).get("cap") and not why else "reinstall"
        if kind == "reinstall" and not why:
            m = self.methods(rec, allow_rollback=True, d=d)
            if not m["recommended"]:
                why += (m["ota"]["why"] or []) + (m["usb"]["why"] or [])
        return {"available": not why, "kind": kind, "why": why,
                "label": "Switch to the previous slot (rollback supported by the bootloader)" if kind == "slot" else "Reinstall the stored image (verified, then transferred again)"}

    def _previous_slot_release(self, d: Dict[str, Any]) -> Optional[str]:
        """The release that the board's inactive slot holds, when that is known for certain: the latest over-the-air install the board confirmed replaced exactly this one,
        and nothing has written the board since (a later USB flash or install makes the inactive slot unknown)."""
        cur = d.get("firmware")
        for j in self.jobs.recent(50, {"flash", "build_flash", "restore"}):
            if j.get("device_id") not in (None, d.get("device_id")) or j["state"] != "DONE":
                continue
            if j.get("method") == "ota" and j.get("version") == cur and j.get("from_version"):
                prev = next((r for r in self.fm.store.releases.values() if r["version"] == j["from_version"] and r.get("deployable")), None)
                return prev["id"] if prev else None
            return None                                        # the most recent completed write was not an over-the-air install of the current image
        dep = max((x for x in self.fm.deployments.values() if x.get("state") == "CONFIRMED" and x.get("device_id") == d.get("device_id")), key=lambda x: x.get("requested_at", 0), default=None)
        if dep and dep["version"] == cur and dep.get("from_version"):
            prev = next((r for r in self.fm.store.releases.values() if r["version"] == dep["from_version"] and r.get("deployable")), None)
            return prev["id"] if prev else None
        return None

    def _installed_env(self) -> str:
        d = self.device()
        for r in self.fm.store.releases.values():
            if r["version"] == d.get("firmware") and r.get("build_env"):
                return r["build_env"]
        return ""

    def _spawn(self, job: Dict[str, Any], fn: Callable[[], None]) -> None:
        def run() -> None:
            try:
                fn()
            except FlashError as e:
                self._fail(job, e.code, e.detail)
            except FirmwareError as e:
                self._fail(job, e.code, e.detail)
            except BuildError as e:
                self._fail(job, e.code, e.detail)
            except Exception as e:                                                  # noqa: BLE001 - a job must always end
                self._fail(job, "INTERNAL", f"{type(e).__name__}: {e}")
        t = threading.Thread(target=run, daemon=True, name=f"torqva-flash-{job['id']}")
        self._threads[job["id"]] = t
        t.start()

    def shutdown(self) -> None:
        """Stop following deployments (the backend is closing). Whatever the board is doing is untouched; the jobs are marked INTERRUPTED at the next start."""
        self._stopping.set()

    def wait(self, job_id: str, timeout: float = 120) -> Dict[str, Any]:
        t = self._threads.get(job_id) or self.builder._threads.get(job_id)          # a Build & Flash job runs in the build worker's thread, flashing after its build
        if t is not None:
            t.join(timeout)
        return self.jobs.public(self.jobs.get(job_id) or {})

    def _fail(self, job: Dict[str, Any], code: str, detail: str) -> None:
        if job["state"] in TERMINAL_STATES:
            return
        self.jobs.log(job, f"[error] {code}: {detail}")
        self.jobs.stage(job, "FAILED", detail, error=f"{code}: {detail}", result={"outcome": "FAILED", "reason": detail})
        self._history(job, "FAILED", detail)

    def _history(self, job: Dict[str, Any], result: str, reason: str = "") -> None:
        self.fm.store.append_history({"kind": "flash_result", "job": job["id"], "job_kind": job["kind"], "release": job.get("release_id"), "version": job.get("version"),
                                      "device": job.get("device_id"), "method": job.get("method"), "result": result, "reason": reason[:300], "source_hash": job.get("source_hash"),
                                      "from_version": job.get("from_version"), "at": self.wall()})

    # ------------------------------------------------------------------ the flash
    def _revalidate(self, job: Dict[str, Any], rec: Dict[str, Any], method: str) -> None:
        """Everything that must still be true at the moment of the transfer, checked again after any wait: the same board, the same artifact, an eligible state."""
        self._check_fresh(job)
        d = self.device()
        if not (d["connected"] and d["handshake"] and d["session_active"]):
            raise FlashError("NO_SESSION", "the board is not connected with an authenticated session")
        if d.get("device_id") != job["device_id"]:
            raise FlashError("DEVICE_CHANGED", f"the connected device is {d.get('device_id')!r}, not the {job['device_id']!r} this request was made for")
        data = self.fm.store.read_image(rec)                  # re-hashes the stored artifact against the release
        if rec["sha256"] != self.fm.release(rec["id"])["sha256"] or len(data) != rec["size"]:
            raise FlashError("ARTIFACT_CHANGED", "the stored image no longer matches the release")
        if method == "ota":
            why = self.fm.eligibility(rec, job["device_id"], allow_rollback=bool(job.get("restore") or job.get("reinstall")), allow_reinstall=False)
            why = [w for w in why if "another deployment is in progress" not in w]
            if why:
                raise FlashError("NOT_ELIGIBLE", "; ".join(why))
        else:
            m = self.methods(rec, allow_rollback=bool(job.get("restore") or job.get("reinstall")))
            if not m["usb"]["available"]:
                raise FlashError("NOT_ELIGIBLE", "; ".join(m["usb"]["why"]) or "USB flashing is not available")

    def _flash(self, job: Dict[str, Any]) -> None:
        try:
            self._flash_inner(job)
        except _Ended:
            return

    def _flash_inner(self, job: Dict[str, Any]) -> None:
        rec = self.fm.release(job["release_id"])
        self.jobs.update(job, cfgx_ts_before=(self.device().get("build") or {}).get("ts_unix"))
        self.jobs.update(job, version=rec["version"], source_hash=rec.get("source_hash"), env=rec.get("build_env"), artifact={"sha256": rec["sha256"], "size": rec["size"], "version": rec["version"]})
        self.jobs.stage(job, "VERIFYING", "re-checking the stored image, the signature, the profile, the partition and the device")
        allow = bool(job.get("restore") or job.get("reinstall"))
        m = self.methods(rec, allow_rollback=allow)
        requested = job.get("method_requested") or "auto"
        method = m["recommended"] if requested == "auto" else requested
        if method not in ("ota", "usb") or not m[method]["available"]:
            # an operation that holds the board is not a reason to refuse: the flash waits for it; every other reason is final
            busy = DEVICE_OPERATIONS.active
            transient_only = busy is not None and method == "ota" and all("another deployment is in progress" in w for w in m["ota"]["why"])
            if not transient_only and not (method == "ota" and not m["ota"]["why"]):
                why = (m[method]["why"] if method in m else []) or (m["ota"]["why"] + m["usb"]["why"]) or ["no way to reach the board is available"]
                raise FlashError("NOT_ELIGIBLE", "; ".join(dict.fromkeys(why)))
        self.jobs.update(job, method=method)
        if method == "ota":
            self._ota(job, rec)
        else:
            self._usb(job, rec)

    # -- over the air
    def _wait_board(self, job: Dict[str, Any]) -> None:
        """While another operation holds the board (a network switch, another flash), wait: bounded, visible, and the request expires rather than running late."""
        deadline = self._clock() + WAIT_FOR_BOARD_S
        shown = ""
        while DEVICE_OPERATIONS.active is not None:
            act = DEVICE_OPERATIONS.active
            if self._stopping.is_set():
                self.jobs.stage(job, "INTERRUPTED", "the backend is closing; nothing was started", error="INTERRUPTED")
                raise _Ended()
            if self._clock() > deadline:
                self.jobs.stage(job, "EXPIRED", f"{act.replace('_', ' ')} was still running after {int(WAIT_FOR_BOARD_S)} s: the request expired and nothing was changed", error="EXPIRED")
                raise _Ended()
            if act != shown:
                self.jobs.stage(job, "WAITING", f"waiting for {act.replace('_', ' ')} to finish; this starts by itself afterwards")
                shown = act
            self._sleep(1.0)
        if shown:
            self.jobs.log(job, f"[torqva] {shown} finished; re-checking the board and the image before starting")

    def _acquire_wait(self, job: Dict[str, Any], rec: Dict[str, Any], method: str) -> None:
        self._wait_board(job)
        self._revalidate(job, rec, method)

    def _take_board(self, job: Dict[str, Any], rec: Optional[Dict[str, Any]], name: str, method: str) -> Any:
        """The board's operation lock, taken only after waiting for it and re-validating (a target that changed while waiting is never flashed)."""
        for _ in range(5):
            self._wait_board(job)
            if rec is not None:
                self._revalidate(job, rec, method)
            else:
                self._revalidate_basic(job)
            try:
                return DEVICE_OPERATIONS.try_acquire(name)
            except OperationBusy:
                continue
        raise FlashError("BUSY", "the board stayed busy with other operations")

    def _ota(self, job: Dict[str, Any], rec: Dict[str, Any]) -> None:
        dep = None
        for _ in range(5):
            self._acquire_wait(job, rec, "ota")
            try:
                dep = self.fm.deploy(rec["id"], job["device_id"], job["requested_by"], rollback=bool(job.get("restore")), reinstall=bool(job.get("reinstall")) and rec["version"] == (self.device().get("firmware") or ""))
                break
            except FirmwareError as e:
                if e.code != "BUSY":                   # somebody took the board between the check and the request: wait again, then check again
                    raise
        if dep is None:
            raise FlashError("BUSY", "the board stayed busy")
        self.jobs.update(job, deployment_id=dep["id"])
        self._follow_deployment(job, rec, dep["id"])

    _STAGE_OF = {"REQUESTED": ("VERIFYING", "request sent; the board is checking it"), "AUTHORIZED": ("VERIFYING", "the board accepted the request"), "PREPARING": ("VERIFYING", "the board is preparing"),
                 "WIFI": ("VERIFYING", "the board is joining its Wi-Fi network"), "MANIFEST": ("VERIFYING", "the board is checking the image's signature"),
                 "DOWNLOADING": ("TRANSFERRING", "the board is downloading the image"), "VERIFYING": ("INSTALLING", "the board is verifying the whole image"),
                 "READY": ("INSTALLING", "installed in the inactive slot; the board restarts next"), "REBOOTING": ("RESTARTING", "the board is restarting"),
                 "WAITING_FOR_RECONNECTION": ("RESTARTING", "waiting for the board to reconnect"), "SELF_TEST": ("VALIDATING", "the new image is running its first-boot checks"),
                 "ROLLBACK": ("VALIDATING", "the new image failed a check; the board is returning to the previous firmware")}

    def _show(self, job: Dict[str, Any], dep: Dict[str, Any], seen: int) -> int:
        """Replay the deployment's recorded state changes into the job's stages (so a fast board that skips ahead between two polls still leaves the whole timeline), and show
        the byte count the board itself reported while it downloads. No percentage is invented."""
        events = dep.get("events") or []
        for ev in events[seen:]:
            if ev["state"] in DEPLOY_TERMINAL:
                continue
            stage, text = self._STAGE_OF.get(ev["state"], ("VERIFYING", ev["state"]))
            self.jobs.stage(job, stage, text)
        if dep["state"] == "DOWNLOADING" and dep.get("total"):
            self.jobs.stage(job, "TRANSFERRING", f"the board is downloading the image: {dep['bytes']} of {dep['total']} bytes", progress=round(100.0 * dep["bytes"] / dep["total"], 1))
        return len(events)

    def _follow_deployment(self, job: Dict[str, Any], rec: Dict[str, Any], dep_id: str, until: float = 3600 * 2) -> None:
        end = self._clock() + until
        seen = 0
        while self._clock() < end:
            if self._stopping.is_set():
                return
            dep = self.fm.deployment(dep_id)
            seen = self._show(job, dep, seen)
            if dep["state"] in DEPLOY_TERMINAL:
                break
            self._sleep(0.5)
        else:
            raise FlashError("TIMEOUT", "the deployment did not finish")
        dep = self.fm.deployment(dep_id)
        st = dep["state"]
        if st == "CONFIRMED":
            return self._validate(job, rec)
        if st == "ROLLED_BACK":
            self.jobs.stage(job, "ROLLED_BACK", dep.get("reason") or "the new image did not pass its first-boot checks; the previous firmware is running again",
                            result={"outcome": "ROLLED_BACK", "reason": dep.get("reason"), "running": self.device().get("firmware")})
            self._history(job, "ROLLED_BACK", dep.get("reason") or "")
            return
        if st == "VERIFICATION_PENDING":
            self.jobs.stage(job, "VERIFICATION_PENDING", dep.get("reason") or "the board has not reported its result yet",
                            result={"outcome": "VERIFICATION_PENDING", "reason": dep.get("reason")})
            self._history(job, "VERIFICATION_PENDING", dep.get("reason") or "")
            return
        raise FlashError(st, dep.get("reason") or "the update failed; the previous firmware remains installed")

    # -- USB
    def _usb(self, job: Dict[str, Any], rec: Dict[str, Any]) -> None:
        held = self._take_board(job, rec, "usb_flash", "usb")
        usb = self.usb_status()
        if not usb["available"]:
            held.release()
            raise FlashError("NOT_ELIGIBLE", usb["why"])
        ac = getattr(self.bridge, "autoconnect", None)
        port = usb["port"]
        run_slot = (self.device().get("ota") or {}).get("run")
        reset_boot_data = run_slot != "ota_0"                      # otadata names the slot to boot; a write to ota_0 only runs if that slot is the one it selects
        try:
            self.jobs.stage(job, "TRANSFERRING", f"releasing {port} for esptool", progress=0.0)
            self.fm.store.append_history({"kind": "usb_flash_requested", "job": job["id"], "release": rec["id"], "version": rec["version"], "device": job["device_id"], "port": port,
                                          "by": job["requested_by"], "at": self.wall()})
            if ac is not None:
                ac.pause()                                   # nothing reopens the port while esptool owns it
            if self.bridge is not None:
                self.bridge.disconnect("firmware flash")
            image = str(self.fm.store.image_path(rec["sha256"]))
            base = [sys.executable, "-m", "esptool", "--chip", "esp32s3", "--port", port, "--baud", ESPTOOL_BAUD]
            self._esptool_run(job, base + ["--after", "no_reset" if reset_boot_data else "hard_reset", "write_flash", "--flash_mode", "keep", "--flash_freq", "keep", "--flash_size", "keep",
                                           APP_OFFSET, image], 0, 90 if reset_boot_data else 100)
            if reset_boot_data:
                self.jobs.stage(job, "INSTALLING", "selecting the application slot that was written", progress=95.0)
                self._esptool_run(job, base + ["erase_region", OTADATA[0], OTADATA[1]], 95, 100)
            self.jobs.stage(job, "RESTARTING", "the board restarts into the new image", progress=100.0)
        finally:
            if ac is not None:
                ac.resume()                                  # the Hardware Manager's own reconnection takes over: it reopens the one USB-serial board
            held.release()
        self.fm.store.append_history({"kind": "usb_flash_transfer_complete", "job": job["id"], "release": rec["id"], "version": rec["version"], "device": job["device_id"], "at": self.wall()})
        self._validate(job, rec, timeout=RECONNECT_S, reconnect_port=port)

    def _esptool_run(self, job: Dict[str, Any], cmd: List[str], lo: float, hi: float) -> None:
        proc = self._popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, shell=False, errors="replace")
        for line in proc.stdout:
            line = line.rstrip()
            self.jobs.log(job, line)
            m = re.search(r"\((\d+) ?%\)", line)
            if m:
                self.jobs.update(job, progress=round(lo + (hi - lo) * min(100, int(m.group(1))) / 100.0, 1))
        code = proc.wait(timeout=60)
        if code != 0:
            raise FlashError("ESPTOOL_FAILED", f"esptool exited with code {code}; the board's application slot may be incomplete: the board keeps its other slot and NVS, retry the flash")

    # -- slot restore
    def _slot_restore(self, job: Dict[str, Any], user: str) -> None:
        rec = self.fm.release(job["release_id"])
        try:
            held = self._take_board(job, None, "slot_rollback", "")
            try:
                plan = self.restore_plan(rec["id"])
                if plan["kind"] != "slot" or not plan["available"]:
                    raise FlashError("NOT_RESTORABLE", "; ".join(plan["why"]) or "the board's other slot no longer holds this release")
                self.jobs.update(job, cfgx_ts_before=(self.device().get("build") or {}).get("ts_unix"))
                self.jobs.stage(job, "RESTORING", "asking the board to select its previous slot")
                ok, why = self.bridge.request_ota_rollback_slot(user, Role.ADMIN)
                if not ok:
                    raise FlashError("ROLLBACK_REFUSED", why)
                self.fm.store.append_history({"kind": "slot_rollback_requested", "job": job["id"], "by": user, "at": self.wall(), "version": rec["version"], "device": job["device_id"]})
                gone_by = self._clock() + 30
                while self.device()["connected"] and self.device().get("firmware") != rec["version"] and self._clock() < gone_by:
                    self._sleep(0.5)
                if self.device()["connected"] and self.device().get("firmware") != rec["version"]:
                    raise FlashError("NO_RESTART", "the board did not restart: it refused the switch (its own checks) or has no valid previous image; the running firmware is unchanged")
                self.jobs.stage(job, "RESTARTING", "the board restarts into the previous image")
            finally:
                held.release()
            self._validate(job, rec, timeout=RECONNECT_S)
        except _Ended:
            return

    def _check_fresh(self, job: Dict[str, Any]) -> None:
        """A request older than STALE_REQUEST_S is never executed. The age counts from when the flash itself was asked for: a Build & Flash job's compile time is not waiting."""
        if self.wall() - (job.get("flash_started_at") or job["created_at"]) > STALE_REQUEST_S:
            self.jobs.stage(job, "EXPIRED", "the request was too old to run: nothing was changed. Start it again.", error="EXPIRED")
            raise _Ended()

    def _revalidate_basic(self, job: Dict[str, Any]) -> None:
        self._check_fresh(job)
        d = self.device()
        if not (d["connected"] and d["handshake"] and d["session_active"]) or d.get("device_id") != job["device_id"]:
            raise FlashError("NO_SESSION", "the board is not connected, or is not the one this request was made for")

    # ------------------------------------------------------------------ the verified result
    def _validate(self, job: Dict[str, Any], rec: Dict[str, Any], timeout: float = 90.0, reconnect_port: Optional[str] = None) -> None:
        """The board must be back, authenticated with its own key, and report the firmware that was installed (its version, and, when the source is known, the source
        fingerprint of an identity frame that arrived AFTER the install: the bridge keeps the last frame of the previous image until a new one comes). Nothing less is a
        success. After a USB flash the port is reopened here, through the Hardware Manager's own connect path, when nothing else did."""
        self.jobs.stage(job, "VALIDATING", "waiting for the board to reconnect and prove its identity")
        end = self._clock() + timeout
        next_try = 0.0
        d: Dict[str, Any] = {}
        while self._clock() < end:
            if self._stopping.is_set():
                return
            d = self.device()
            if reconnect_port and self._reconnect is not None and not d["connected"] and self._clock() >= next_try:
                next_try = self._clock() + 3.0
                try:
                    self._reconnect(reconnect_port)
                except Exception:                                                    # noqa: BLE001 - the board is still restarting, or another opener won: look again
                    pass
            if d["connected"] and d["handshake"] and d["session_active"] and d.get("device_id") == job["device_id"] and d.get("firmware") == rec["version"]:
                break
            self._sleep(1.0)
        else:
            self.jobs.stage(job, "VERIFICATION_PENDING", f"the board has not yet reconnected and reported version {rec['version']}; check it in the Hardware Manager",
                            result={"outcome": "VERIFICATION_PENDING", "expected": rec["version"], "reported": d.get("firmware")})
            self._history(job, "VERIFICATION_PENDING", "no matching report after the restart")
            return
        want_src = rec.get("source_hash")
        fresh_end = self._clock() + FRESH_IDENTITY_S
        while want_src and self._clock() < fresh_end:
            b = d.get("build") or {}
            if b.get("src") and b.get("ts_unix") != job.get("cfgx_ts_before"):
                break
            self._sleep(1.0)
            d = self.device()
        build = d.get("build") or {}
        fresh = bool(build.get("src")) and build.get("ts_unix") != job.get("cfgx_ts_before")
        src_ok = None if not want_src or not fresh else (build["src"] == want_src)
        if src_ok is False:
            raise FlashError("IDENTITY_MISMATCH", f"the board reports version {rec['version']} but source fingerprint {build.get('src')}, not {want_src}: it is not the image that was built")
        telemetry = bool(d.get("telemetry_fresh"))
        idle = d.get("drive") == "IDLE" or d.get("drive") is None
        if not idle:
            raise FlashError("UNEXPECTED_MOTION_STATE", "the board reports a running drive after the update; stop it from the Overview page and investigate")
        note = ("" if telemetry else " (live telemetry has not resumed yet)") + (" (the board has not yet reported its source fingerprint)" if want_src and src_ok is None else "")
        result = {"outcome": "INSTALLED_VERIFIED", "version": rec["version"], "previous": job.get("from_version"), "identity": {"device": job["device_id"], "version_matches": True,
                  "source_matches": src_ok, "authenticated": True}, "essential": {"telemetry_fresh": telemetry, "drive_idle": idle}, "method": job.get("method")}
        self.jobs.stage(job, "DONE", f"version {rec['version']} is running; identity and the authenticated session verified{note}", result=result)
        self._history(job, "INSTALLED_VERIFIED", "")
        self._announce(rec, job)

    def _announce(self, rec: Dict[str, Any], job: Dict[str, Any]) -> None:
        """Tell the Hardware Manager's registry that the board's firmware changed, so every open page re-reads the inventory, capabilities, pins and calibration status."""
        if self._notify is not None:
            try:
                self._notify(rec["version"], job.get("device_id"), f"Firmware {rec['version']} installed and verified by the Firmware Manager ({job.get('method') or 'update'})")
            except Exception:                                                        # noqa: BLE001 - a page that cannot be told never changes the result
                pass

    # ------------------------------------------------------------------ start-up
    def resume(self) -> List[str]:
        """After a backend restart: a job whose over-the-air deployment the Firmware Manager restored is followed to its real end; every other unfinished job is INTERRUPTED."""
        def reattach(j: Dict[str, Any]) -> bool:
            dep = self.fm.deployments.get(j.get("deployment_id") or "")
            return bool(dep and dep["state"] not in DEPLOY_TERMINAL and j["kind"] in ("flash", "build_flash", "restore"))
        for j in self.jobs.active({"flash", "build_flash", "restore"}):
            if reattach(j):
                rec = self.fm.release(j["release_id"])
                self._spawn(j, lambda j=j, rec=rec: self._follow_deployment(j, rec, j["deployment_id"]))
        return self.jobs.interrupt_orphans(reattach)


class _Ended(Exception):
    """A job reached a terminal state by itself (it expired); unwinding only."""
