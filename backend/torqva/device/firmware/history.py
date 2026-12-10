"""The Firmware Manager's History tab: one row per firmware release, made only from what the backend recorded.

Nothing is invented: a release is INSTALLED only when the connected board reports its version (and, when both are known, its source fingerprint); PREVIOUS only when a
verified install or a device-confirmed deployment of it is on record; BUILT / UPLOADED when it was never installed; FAILED / ROLLED_BACK from the recorded attempts.
The rows come from the immutable release index, the persistent job records and the deployment records kept by the Firmware Manager (older deployments that predate the job
records are included, once).
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from .firmware import FirmwareManager, PROFILES
from .flash import FlashService
from .jobs import JobBook

FLASH_KINDS = {"flash", "build_flash", "restore"}


def _attempts(fm: FirmwareManager, jobs: JobBook) -> Dict[str, List[Dict[str, Any]]]:
    by_release: Dict[str, List[Dict[str, Any]]] = {}
    seen_deps = set()
    for j in sorted(jobs.jobs.values(), key=lambda x: x["created_at"]):
        if j["kind"] not in FLASH_KINDS or not j.get("release_id"):
            continue
        if j.get("deployment_id"):
            seen_deps.add(j["deployment_id"])
        res = (j.get("result") or {}).get("outcome") or {"DONE": "INSTALLED_VERIFIED"}.get(j["state"], j["state"])
        by_release.setdefault(j["release_id"], []).append({
            "id": j["id"], "kind": j["kind"], "method": j.get("method"), "result": res if j["state"] != "DONE" else "INSTALLED_VERIFIED", "state": j["state"],
            "at": j.get("finished_at") or j["created_at"], "started_at": j["created_at"], "by": j.get("requested_by"), "device": j.get("device_id"),
            "from_version": j.get("from_version"), "reason": j.get("error") or (j.get("result") or {}).get("reason") or "", "identity": (j.get("result") or {}).get("identity"),
            "source_hash": j.get("source_hash"), "reconciled": bool((j.get("result") or {}).get("reconciled"))})
    for dep in fm.deployments.values():
        if dep["id"] in seen_deps:
            continue
        by_release.setdefault(dep["release"], []).append({
            "id": dep["id"], "kind": "deployment", "method": "ota", "result": {"CONFIRMED": "INSTALLED_VERIFIED"}.get(dep["state"], dep["state"]), "state": dep["state"],
            "at": dep.get("requested_at"), "started_at": dep.get("requested_at"), "by": dep.get("requested_by"), "device": dep.get("device_id"),
            "from_version": dep.get("from_version"), "reason": dep.get("reason") or "", "identity": None, "source_hash": None})
    for rows in by_release.values():
        rows.sort(key=lambda a: a["at"] or 0)
    return by_release


def _replaced(fm: FirmwareManager, jobs: JobBook) -> List[tuple]:
    """(version, source fingerprint or None) of every firmware that a VERIFIED installation replaced on a board: it was running, so it was the installed firmware before."""
    out: List[tuple] = []
    for j in jobs.jobs.values():
        if j["kind"] in FLASH_KINDS and j["state"] == "DONE" and j.get("from_version"):
            out.append((j["from_version"], j.get("from_source_hash")))
    job_deps = {j.get("deployment_id") for j in jobs.jobs.values()}
    for dep in fm.deployments.values():
        if dep["state"] == "CONFIRMED" and dep["id"] not in job_deps and dep.get("from_version"):
            out.append((dep["from_version"], None))
    return out


def build_history(fm: FirmwareManager, jobs: JobBook, flash: FlashService, device: Dict[str, Any], snapshot: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    attempts = _attempts(fm, jobs)
    replaced = _replaced(fm, jobs)
    src = ((snapshot or {}).get("device_build") or {}).get("src")
    connected = bool(device.get("connected") and device.get("handshake"))
    running = device.get("firmware") if connected else None
    rows: List[Dict[str, Any]] = []
    installed_id: Optional[str] = None
    for rec in fm.store.releases.values():
        if running and rec["version"] == running and (not rec.get("source_hash") or not src or rec["source_hash"] == src):
            installed_id = rec["id"]
    for rec in fm.store.releases.values():
        att = attempts.get(rec["id"], [])
        verified = [a for a in att if a["result"] == "INSTALLED_VERIFIED"]
        last = att[-1] if att else None
        recovered = any(a["kind"] == "restore" and a["result"] == "INSTALLED_VERIFIED" for a in att)
        if rec["id"] == installed_id:
            status = "INSTALLED"
        elif verified or any(v == rec["version"] and (not h or not rec.get("source_hash") or h == rec["source_hash"]) for v, h in replaced):
            status = "PREVIOUS"
        elif last and last["result"] in ("FAILED", "REFUSED", "EXPIRED", "CANCELLED", "INTERRUPTED"):
            status = "FAILED"
        elif last and last["result"] == "ROLLED_BACK":
            status = "ROLLED_BACK"
        elif last and last["result"] == "VERIFICATION_PENDING":
            status = "VERIFICATION_PENDING"
        elif rec.get("source") == "built":
            status = "BUILT" if rec.get("deployable") else "BUILT_NOT_DEPLOYABLE"
        else:
            status = "UPLOADED" if rec.get("deployable") else "UPLOADED_NOT_DEPLOYABLE"
        plan = flash.restore_plan(rec["id"], device) if status in ("PREVIOUS", "BUILT", "UPLOADED", "FAILED", "ROLLED_BACK") else {"available": False, "kind": None, "why": ["this is the installed firmware" if status == "INSTALLED" else "not available"], "label": ""}
        sig = (rec.get("checks") or {}).get("signature") or {}
        rows.append({
            "id": rec["id"], "version": rec["version"], "name": rec.get("name") or rec["version"], "status": status, "recovered": recovered, "installed": rec["id"] == installed_id,
            "source": rec.get("source") or "uploaded", "built_at": rec.get("built_at"), "uploaded_at": rec.get("uploaded_at"), "at": rec.get("built_at") or rec.get("uploaded_at"),
            "size": rec.get("size"), "sha256": rec.get("sha256"), "profile": rec.get("profile") or "", "profile_label": PROFILES.get(rec.get("profile") or "", rec.get("profile")),
            "deployable": bool(rec.get("deployable")), "signature": sig.get("status") or "UNAVAILABLE", "checks": rec.get("checks") or {},
            "source_hash": rec.get("source_hash"), "build_env": rec.get("build_env"), "workspace_revision": rec.get("workspace_revision"), "changed_files": rec.get("changed_files") or [],
            "built_by": rec.get("built_by"), "uploaded_by": rec.get("uploaded_by"), "signing": rec.get("signing"), "build_seconds": rec.get("build_seconds"),
            "attempts": att[-8:], "last_result": last["result"] if last else None, "restore": {"available": plan["available"], "kind": plan["kind"], "why": plan["why"], "label": plan["label"]}})
    rows.sort(key=lambda r: r["at"] or 0, reverse=True)
    return {"rows": rows, "installed": {"version": running, "source_hash": src, "release_id": installed_id, "listed": installed_id is not None if running else None,
                                         "connected": connected, "device_id": device.get("device_id")}}
