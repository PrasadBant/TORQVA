"""HTTP surface of the Firmware Manager: Update Firmware, Code Editor, History. Mounted by torqva.api.routes.create_router.

Authority: reading (status, source, jobs, history) needs any signed-in role; saving source, building, uploading, flashing and restoring are ADMIN only and audited. The
Hardware Manager keeps the ports, USB connection, Wi-Fi switching and inventory; these routes use its bridge, its operation lock and its registry and add none.
The two device-facing routes (/firmware/ota/{release}/manifest and /image) take no bearer token (the device has none): they need the one-time token of the active
deployment, are valid only for that release, and answer every failure the same way. They are served over HTTPS at the device-facing URL: the gateway address the provisioner
resolves now, or the operator's explicit TORQVA_OTA_PUBLIC_BASE_URL (an external deployment), which is reported when it is stale or unreachable.
Nothing here starts, stops or configures the motor, and no signing key or passphrase ever appears in a response.
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from fastapi import Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, PlainTextResponse, Response
from pydantic import BaseModel, Field

from torqva.access.auth import Principal
from torqva.device.firmware import signing
from torqva.device.firmware.assistant import AssistantError, FirmwareAssistant
from torqva.device.firmware.builder import ENVIRONMENTS, BuildError, Builder
from torqva.device.firmware.firmware import FirmwareError, FirmwareManager
from torqva.device.firmware.flash import FlashError, FlashService
from torqva.device.firmware.history import build_history
from torqva.device.firmware.jobs import JobBook
from torqva.device.firmware.studio import REPO_FIRMWARE, Studio, StudioError
from torqva.device.transport import SerialTransport
from torqva.models.schemas import Role

MAX_UPLOAD_READ = 8 * 1024 * 1024          # read at most this much from a request, whatever the configured image limit
TEMPLATE_ROOT = Path(__file__).resolve().parents[1] / "device" / "firmware" / "templates"
PROJECTS = ("torqva", "experiment")
METHODS = ("auto", "ota", "usb")


class SaveIn(BaseModel):
    files: Dict[str, Optional[str]] = Field(max_length=200)
    expect_revision: Optional[int] = None
    expect_bytes: Dict[str, int] = Field(default_factory=dict, max_length=200)      # the sender's own UTF-8 length of each file: a mismatch means the text arrived incomplete
    expect_lines: Dict[str, int] = Field(default_factory=dict, max_length=200)      # the sender's line count of each (LF-normalised) file
    expect_sha256: Dict[str, str] = Field(default_factory=dict, max_length=200)     # the sender's SHA-256 (hex) of each (LF-normalised) file
    allow_shrink: List[str] = Field(default_factory=list, max_length=200)           # files the operator confirmed may become less than half their size


class ConfigIn(BaseModel):
    deps: List[str] = Field(default_factory=list, max_length=24)
    flags: List[str] = Field(default_factory=list, max_length=24)
    expect_revision: Optional[int] = None


class ResetIn(BaseModel):
    path: str = Field(max_length=200)
    expect_revision: Optional[int] = None


class RestoreRevisionIn(BaseModel):
    expect_revision: int


class BuildIn(BaseModel):
    project: str = Field(default="torqva", pattern=r"^(torqva|experiment)$")
    env: str = Field(default="", max_length=40)
    version: str = Field(default="", max_length=24)


class BuildFlashIn(BaseModel):
    env: str = Field(default="", max_length=40)
    method: str = Field(default="auto", pattern=r"^(auto|ota|usb)$")
    device_id: str = Field(default="", max_length=64)


class FlashIn(BaseModel):
    release_id: str = Field(pattern=r"^[0-9a-f]{12}$")
    method: str = Field(default="auto", pattern=r"^(auto|ota|usb)$")
    device_id: str = Field(default="", max_length=64)


class RestoreIn(BaseModel):
    release_id: str = Field(pattern=r"^[0-9a-f]{12}$")
    device_id: str = Field(default="", max_length=64)


class AssistantIn(BaseModel):
    task: str = Field(max_length=40)
    context: str = Field(max_length=40000)
    consent_external: bool = False


def _err(e: Exception) -> HTTPException:
    return HTTPException(status_code=getattr(e, "status", 400), detail={"code": getattr(e, "code", "ERROR"), "message": getattr(e, "detail", str(e))})


def build_stack(service) -> None:
    """Create the Firmware Manager's parts once per service: the release library, the two source workspaces, the job book, the build worker and the flash service."""
    if getattr(service, "firmware", None) is None:
        from torqva.device.lan_address import OverrideCheck
        from torqva.device.provisioning import ProvisioningError
        prov = getattr(service, "provisioner", None)

        def gateway_url() -> str:
            """The address the board's link dials, the same one the provisioner offers (committed switch, selected adapter, default route)."""
            try:
                return prov.default_base_url()
            except ProvisioningError:
                return ""
        wifi = getattr(service, "laptop_wifi", None)
        service.firmware = FirmwareManager(getattr(service, "bridge", None), base_url_provider=gateway_url if prov is not None else None,
                                           override_check=OverrideCheck(wifi, prov.secrets_dir) if prov is not None and wifi is not None else None)
    fm: FirmwareManager = service.firmware
    root = Path(fm.store.root)
    if getattr(service, "firmware_jobs", None) is None:
        service.firmware_jobs = JobBook(root / "jobs")
    if getattr(service, "firmware_studio", None) is None:
        import os
        service.firmware_studio = Studio(root / "studio" / "torqva", REPO_FIRMWARE, os.environ.get("TORQVA_OTA_PUBLIC_KEY"))
        service.experiment_studio = Studio(root / "studio" / "experiment", TEMPLATE_ROOT / "experiment", None, build_files=("platformio.ini",), trusted_key=False, deps_section=None)
    if getattr(service, "firmware_builder", None) is None or service.firmware_builder.fm is not fm:        # the release library was replaced (tests do): follow it
        service.firmware_builder = Builder(fm, service.firmware_studio, service.firmware_jobs, root / "build", experiment=service.experiment_studio)
        service.firmware_flash = None
    if getattr(service, "firmware_flash", None) is None:
        watch = getattr(service, "hardware_watch", None)

        def notify(version: str, device_id: Optional[str], text: str) -> None:
            if watch is not None:
                watch.firmware_installed(version, device_id, text)
        bridge = getattr(service, "bridge", None)

        def reconnect(port: str) -> None:
            """Reopen the board's USB port after a USB flash through the Hardware Manager's own path (the bridge still owns the open, the handshake and the session)."""
            if bridge is not None and not bridge.connected:
                bridge.connect(SerialTransport(port, getattr(getattr(bridge, "autoconnect", None), "baud", 115200)))
        service.firmware_flash = FlashService(fm, service.firmware_builder, service.firmware_jobs, bridge=bridge, notify=notify, reconnect=reconnect)
        service.firmware_flash.resume()
    if getattr(service, "firmware_assistant", None) is None:
        service.firmware_assistant = FirmwareAssistant()


def add_firmware_routes(r, service, need: Callable, audit: Callable) -> None:
    build_stack(service)
    fm: FirmwareManager = service.firmware
    jobs: JobBook = service.firmware_jobs
    builder: Builder = service.firmware_builder
    flash: FlashService = service.firmware_flash
    assistant: FirmwareAssistant = service.firmware_assistant
    studios = {"torqva": service.firmware_studio, "experiment": service.experiment_studio}
    signing_cache: Dict[str, Any] = {"at": 0.0, "value": None}

    def studio_of(project: str) -> Studio:
        if project not in studios:
            raise HTTPException(status_code=404, detail={"code": "BAD_PROJECT", "message": "project must be torqva or experiment"})
        return studios[project]

    def signing_state() -> Dict[str, Any]:
        if signing_cache["value"] is None or time.monotonic() - signing_cache["at"] > 30:
            signing_cache.update(at=time.monotonic(), value=signing.signing_status(fm.verifier.fingerprint))
        return signing_cache["value"]

    # ---------------------------------------------------------------- status
    @r.get("/firmware/status")
    def firmware_status(p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        dev = fm.device()
        meth = flash.methods(None, d=dev)
        hist = fm.store.releases
        installed = next((x for x in hist.values() if dev.get("firmware") and x["version"] == dev["firmware"]), None)
        rec_env, rec_why = builder.choose_environment(dev, flash.installed_env())
        recommended = {"recommended_env": rec_env, "recommended_why": rec_why, "feature_loss": {name: lost for name in ENVIRONMENTS if (lost := builder.feature_loss(name, dev))}}
        return {"device": dev, "config": fm.config(), "current": fm.current(), "signing": signing_state(), "infrastructure": {**builder.status(), **recommended}, "methods": meth, "usb": flash.usb_status(dev),
                "installed_release": None if installed is None else {"id": installed["id"], "version": installed["version"], "source_hash": installed.get("source_hash"), "build_env": installed.get("build_env")},
                "active": [jobs.public(j) for j in jobs.active({"flash", "build_flash", "restore", "build"})][:3], "storage_problem": jobs.load_problem,
                "motor_operation": "Firmware updates never enable motor operation. Physical operation is directly controlled by the operator on Overview."}

    # ---------------------------------------------------------------- the Code Editor workspace
    @r.get("/firmware/studio/{project}/tree")
    def studio_tree(project: str, p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        s = studio_of(project)
        out = s.tree()
        out["project"] = project
        out["environments"] = ENVIRONMENTS if project == "torqva" else {"experiment_s3": {"label": "Experiment ESP32-S3 (isolated, build only)", "kind": "experiment"}}
        return out

    @r.get("/firmware/studio/{project}/file")
    def studio_file(project: str, path: str = Query(max_length=200), p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        try:
            return studio_of(project).read(path)
        except StudioError as e:
            raise _err(e)

    @r.put("/firmware/studio/{project}/files")
    def studio_save(project: str, body: SaveIn, p: Principal = Depends(need(Role.ADMIN))) -> Dict[str, Any]:
        try:
            out = studio_of(project).save(p.user, body.files, body.expect_revision, body.expect_bytes, body.allow_shrink, body.expect_lines, body.expect_sha256)
        except StudioError as e:
            raise _err(e)
        audit(p, "firmware_source_saved", project=project, files=sorted(body.files)[:12], revision=out["revision"])
        return out

    @r.post("/firmware/studio/{project}/reset")
    def studio_reset(project: str, body: ResetIn, p: Principal = Depends(need(Role.ADMIN))) -> Dict[str, Any]:
        try:
            out = studio_of(project).reset(p.user, body.path, body.expect_revision)
        except StudioError as e:
            raise _err(e)
        audit(p, "firmware_source_reset", project=project, path=body.path[:120])
        return out

    @r.put("/firmware/studio/{project}/config")
    def studio_config(project: str, body: ConfigIn, p: Principal = Depends(need(Role.ADMIN))) -> Dict[str, Any]:
        try:
            out = studio_of(project).set_config(p.user, body.deps, body.flags, body.expect_revision)
        except StudioError as e:
            raise _err(e)
        audit(p, "firmware_build_config_saved", project=project, deps=len(body.deps), flags=len(body.flags))
        return out

    @r.get("/firmware/studio/{project}/revisions")
    def studio_revisions(project: str, p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        return {"revisions": studio_of(project).revisions()}

    @r.get("/firmware/studio/{project}/revisions/{n}")
    def studio_revision(project: str, n: int, p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        try:
            return studio_of(project).revision(n)
        except StudioError as e:
            raise _err(e)

    @r.get("/firmware/studio/{project}/revisions/{n}/file")
    def studio_revision_file(project: str, n: int, path: str = Query(max_length=200), p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        try:
            return studio_of(project).revision_file(n, path)
        except StudioError as e:
            raise _err(e)

    @r.get("/firmware/studio/{project}/revisions/{n}/diff")
    def studio_revision_diff(project: str, n: int, against: str = Query(default="current", max_length=12), p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        try:
            return studio_of(project).revision_diff(n, against)
        except StudioError as e:
            raise _err(e)

    @r.post("/firmware/studio/{project}/revisions/{n}/restore")
    def studio_revision_restore(project: str, n: int, body: RestoreRevisionIn, p: Principal = Depends(need(Role.ADMIN))) -> Dict[str, Any]:
        try:
            out = studio_of(project).restore(p.user, n, body.expect_revision)
        except StudioError as e:
            raise _err(e)
        audit(p, "firmware_source_restored", project=project, from_revision=n, revision=out["revision"])
        return out

    # ---------------------------------------------------------------- build / build & flash / jobs
    @r.post("/firmware/builds")
    def firmware_build(body: BuildIn, p: Principal = Depends(need(Role.ADMIN))) -> Dict[str, Any]:
        busy = next(iter(jobs.active({"flash", "build_flash", "restore"})), None)         # a build never starts beside a deployment (the reverse is refused by the flash service)
        if busy is not None:
            raise HTTPException(status_code=409, detail={"code": "BUSY", "message": f"a firmware operation is already running ({busy['kind']} {busy['id']}); wait for it to finish"})
        try:
            job = builder.start(p.user, project=body.project, env=body.env, version=body.version, register=body.project == "torqva")
        except BuildError as e:
            raise _err(e)
        audit(p, "firmware_build_started", job=job["id"], project=body.project, env=job.get("env"), duplicate=bool(job.get("duplicate")))
        return job

    @r.post("/firmware/build-flash")
    def firmware_build_flash(body: BuildFlashIn, p: Principal = Depends(need(Role.ADMIN))) -> Dict[str, Any]:
        try:
            job = flash.start_build_flash(p.user, body.env, body.method, body.device_id)
        except (FlashError, BuildError) as e:
            raise _err(e)
        audit(p, "firmware_build_flash_started", job=job["id"], env=job.get("env"), method=body.method, device=job.get("device_id"), duplicate=bool(job.get("duplicate")))
        return job

    @r.post("/firmware/flash")
    def firmware_flash(body: FlashIn, p: Principal = Depends(need(Role.ADMIN))) -> Dict[str, Any]:
        try:
            job = flash.start_flash(p.user, body.release_id, body.method, body.device_id)
        except (FlashError, FirmwareError) as e:
            audit(p, "firmware_flash_refused", release=body.release_id, device=body.device_id, code=getattr(e, "code", ""), reason=str(getattr(e, "detail", e))[:200])
            raise _err(e)
        audit(p, "firmware_flash_started", job=job["id"], release=body.release_id, version=job.get("version"), method=body.method, device=job.get("device_id"), duplicate=bool(job.get("duplicate")))
        return job

    @r.post("/firmware/restore")
    def firmware_restore(body: RestoreIn, p: Principal = Depends(need(Role.ADMIN))) -> Dict[str, Any]:
        try:
            job = flash.start_restore(p.user, body.release_id, body.device_id)
        except (FlashError, FirmwareError) as e:
            audit(p, "firmware_restore_refused", release=body.release_id, code=getattr(e, "code", ""), reason=str(getattr(e, "detail", e))[:200])
            raise _err(e)
        audit(p, "firmware_restore_started", job=job["id"], release=body.release_id, version=job.get("version"), method=job.get("method"), duplicate=bool(job.get("duplicate")))
        return job

    @r.get("/firmware/jobs")
    def firmware_jobs(limit: int = Query(30, ge=1, le=100), p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        return {"jobs": [{k: v for k, v in jobs.public(j).items() if k != "logs"} for j in jobs.recent(limit)]}

    @r.get("/firmware/jobs/{job_id}")
    def firmware_job(job_id: str, p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        job = jobs.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail={"code": "UNKNOWN_JOB", "message": "no such job"})
        return jobs.public(job)

    @r.get("/firmware/jobs/{job_id}/log")
    def firmware_job_log(job_id: str, p: Principal = Depends(need(Role.VIEWER))) -> Response:
        if jobs.get(job_id) is None:
            raise HTTPException(status_code=404, detail={"code": "UNKNOWN_JOB", "message": "no such job"})
        return PlainTextResponse(jobs.full_log(job_id) or "\n".join(jobs.get(job_id).get("logs", [])), headers={"Cache-Control": "no-store"})

    @r.post("/firmware/jobs/{job_id}/cancel")
    def firmware_job_cancel(job_id: str, p: Principal = Depends(need(Role.ADMIN))) -> Dict[str, Any]:
        try:
            job = builder.cancel(job_id)
        except BuildError as e:
            raise _err(e)
        audit(p, "firmware_job_cancelled", job=job_id)
        return job

    @r.get("/firmware/experiment/artifacts/{sha}")
    def experiment_artifact(sha: str, p: Principal = Depends(need(Role.ADMIN))) -> Response:
        path = builder.work_root / "experiment_artifacts" / f"{sha}.bin"
        if not (len(sha) == 64 and all(c in "0123456789abcdef" for c in sha)) or not path.is_file():
            raise HTTPException(status_code=404, detail={"code": "UNKNOWN_ARTIFACT", "message": "no such experiment artifact"})
        return FileResponse(path, media_type="application/octet-stream", filename=f"experiment-{sha[:12]}.bin")

    # ---------------------------------------------------------------- history and releases
    @r.get("/firmware/history")
    def firmware_history(p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        flash.reconcile()                              # an interrupted or pending job the board itself now confirms is settled first (evidence recorded in the job)
        dev = fm.device()
        snap = service.bridge.snapshot() if getattr(service, "bridge", None) is not None else {}
        out = build_history(fm, jobs, flash, dev, snap)
        out["jobs"] = [{k: v for k, v in jobs.public(j).items() if k != "logs"} for j in jobs.recent(30, {"flash", "build_flash", "restore"})]
        return out

    @r.get("/firmware/releases")
    def firmware_releases(p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        return {"releases": fm.releases(), "config": fm.config()}

    @r.get("/firmware/releases/{rid}")
    def firmware_release(rid: str, p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        try:
            rec = fm.public_release(fm.release(rid))
            dev = fm.device()
            rec["eligibility"] = fm.eligibility(fm.release(rid), dev.get("device_id") or "", device=dev)
            rec["methods"] = flash.methods(fm.release(rid), d=dev)
            rec["restore"] = flash.restore_plan(rid, dev)
        except FirmwareError as e:
            raise _err(e)
        return rec

    @r.post("/firmware/releases")
    async def firmware_upload(file: UploadFile = File(...), signature: str = Form(""), signature_file: Optional[UploadFile] = File(None), version: str = Form(""),
                              notes: str = Form(""), description: str = Form(""), p: Principal = Depends(need(Role.ADMIN))) -> Dict[str, Any]:
        name = (file.filename or "").lower()
        if not name.endswith(".bin"):
            raise HTTPException(status_code=400, detail={"code": "NOT_A_BIN", "message": "choose the compiled application image (.bin); source files, bootloaders and partition tables are not accepted"})
        data = await file.read(min(MAX_UPLOAD_READ, fm.max_bytes + 1))
        if len(data) > fm.max_bytes:
            raise HTTPException(status_code=413, detail={"code": "TOO_LARGE", "message": f"larger than the inactive OTA partition ({fm.max_bytes} bytes)"})
        sig = signature.strip()
        if signature_file is not None and signature_file.filename:
            raw = await signature_file.read(4097)
            if len(raw) > 4096:
                raise HTTPException(status_code=413, detail={"code": "SIGNATURE_TOO_LARGE", "message": "a signature file is a short text file"})
            sig = raw.decode("ascii", errors="ignore").strip()
        try:
            rec = await run_in_threadpool(fm.upload, data, sig[:200], p.user, version.strip()[:24], notes, description, file.filename or "")       # image parsing, hashing, signature check and the store write run off the event loop
        except FirmwareError as e:
            audit(p, "firmware_upload_rejected", file=name[:64], code=e.code)
            raise _err(e)
        audit(p, "firmware_reused" if rec.get("already_exists") else "firmware_uploaded", release=rec["id"], version=rec["version"], sha256=rec["sha256"], deployable=rec["deployable"])
        rec["methods"] = flash.methods(fm.release(rec["id"]))
        return rec

    @r.get("/firmware/deployments")
    def firmware_deployments(p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        return {"current": fm.current(), "history": fm.store.history(200)}

    @r.get("/firmware/deployments/{dep_id}")
    def firmware_deployment(dep_id: str, p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        try:
            return fm.deployment(dep_id)
        except FirmwareError as e:
            raise _err(e)

    # ---------------------------------------------------------------- advisory assistant (collapsed in the page; never required)
    @r.get("/firmware/assistant/status")
    def firmware_assistant_status(p: Principal = Depends(need(Role.VIEWER))) -> Dict[str, Any]:
        return assistant.status()

    @r.post("/firmware/assistant/analyze")
    def firmware_assistant_analyze(body: AssistantIn, p: Principal = Depends(need(Role.ADMIN))) -> Dict[str, Any]:
        try:
            result = assistant.analyze(body.task, body.context, body.consent_external)
        except AssistantError as e:
            raise _err(e)
        audit(p, "firmware_ai_analysis", task=body.task, characters=min(len(body.context), 40000), model=result["model"])
        return result

    # ---------------------------------------------------------------- device-facing (one-time token; no bearer)
    @r.get("/firmware/ota/{rid}/manifest")
    def ota_manifest(rid: str, t: str = Query("", max_length=64)) -> Dict[str, Any]:
        try:
            return fm.manifest(rid, t)
        except FirmwareError:
            raise HTTPException(status_code=403, detail="download not authorized")

    @r.get("/firmware/ota/{rid}/image")
    def ota_image(rid: str, request: Request, t: str = Query("", max_length=64)) -> Response:
        try:
            path = fm.image_file(rid, t)
        except FirmwareError:
            raise HTTPException(status_code=403, detail="download not authorized")
        rng = request.headers.get("range", "").strip()
        if rng.startswith("bytes="):
            total = path.stat().st_size
            spec = rng[6:].split(",", 1)[0].strip()
            s_part, _, e_part = spec.partition("-")
            try:
                start = int(s_part) if s_part else max(0, total - int(e_part))
                end = int(e_part) if (s_part and e_part) else total - 1
            except ValueError:
                start, end = -1, -1
            if start < 0 or end < start or start >= total:
                raise HTTPException(status_code=416, detail="requested range not satisfiable", headers={"Content-Range": f"bytes */{total}"})
            end = min(end, total - 1)
            with path.open("rb") as fh:
                fh.seek(start)
                chunk = fh.read(end - start + 1)
            return Response(
                content=chunk,
                status_code=206,
                media_type="application/octet-stream",
                headers={
                    "Content-Range": f"bytes {start}-{end}/{total}",
                    "Accept-Ranges": "bytes",
                    "Content-Length": str(len(chunk)),
                    "Cache-Control": "no-store",
                },
            )
        return FileResponse(path, media_type="application/octet-stream", headers={"Cache-Control": "no-store", "Accept-Ranges": "bytes"})
