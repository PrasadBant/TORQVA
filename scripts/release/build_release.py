"""Release evidence for one commit: versions, lock hashes, software bills of materials and SHA-256 checksums, written to a folder outside the repository.

    python scripts/release/build_release.py --out <folder outside the repository> [--allow-dirty]

It publishes nothing: no tag, no push, no upload, and it builds no binary. Standard library only; `git` and `npm` are called, and npm reads the lock file only
(frontend/node_modules is not touched). The application version has ONE source: the version= of the FastAPI app in backend/main.py.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
LOCKS = ("backend/requirements.lock", "docker/app/build-requirements.lock", "frontend/package-lock.json")


class ReleaseError(Exception):
    pass


def _text(rel: str) -> str:
    return (REPO / rel).read_text(encoding="utf-8")


def _one(rel: str, pattern: str) -> str:
    found = re.search(pattern, _text(rel), re.MULTILINE)
    if not found:
        raise ReleaseError(f"no version found in {rel}")
    return found.group(1)


def _sha256(path: Path) -> str:
    """Line endings are normalised for text locks so that a Windows and a Linux checkout of one commit agree."""
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def _run(cmd: list, cwd: Path = REPO) -> str:
    exe = shutil.which(cmd[0])
    if exe is None:
        raise ReleaseError(f"{cmd[0]} is not on PATH")
    done = subprocess.run([exe, *cmd[1:]], cwd=cwd, capture_output=True, text=True, encoding="utf-8", timeout=300)
    if done.returncode:
        raise ReleaseError(f"{' '.join(cmd[:3])} failed: {done.stderr.strip()[-400:]}")
    return done.stdout


def versions() -> dict:
    """The four version lines that move independently (docs/deployment/RELEASE_PROCESS.md)."""
    models = {}
    for meta in sorted((REPO / "backend/torqva/edge_ai/artifacts").glob("*/metadata.json")):
        models[meta.parent.name] = _sha256(meta)
    return {
        "application": _one("backend/main.py", r'FastAPI\(.*?version="([^"]+)"'),
        "frontend_package": json.loads(_text("frontend/package.json"))["version"],
        "firmware_source": _one("firmware/src/drivers/config_pins.h", r'#define\s+TORQVA_FW_VERSION\s+"([^"]+)"'),
        "simulation_engine": _one("backend/torqva/simulation/sim.py", r'^ENGINE_VERSION = "([^"]+)"'),
        "edge_ai_models": models,                       # model folder -> SHA-256 of its metadata.json
    }


def python_sbom(lock_text: str, app_version: str) -> dict:
    """CycloneDX 1.5 from the hashed lock: exactly the pinned distributions, with the lock's environment marker where there is one."""
    components = []
    for block in re.split(r"\n(?=[A-Za-z0-9])", lock_text.replace("\r\n", "\n")):
        head = re.match(r"^([A-Za-z0-9_.-]+)==([^\s;\\]+)(?:\s*;\s*([^\\\n]+))?", block)
        if not head:
            continue
        name, version, marker = head.group(1).lower(), head.group(2), (head.group(3) or "").strip()
        item = {"type": "library", "name": name, "version": version, "purl": f"pkg:pypi/{name}@{version}",
                "properties": [{"name": "torqva:artifact-sha256", "value": h} for h in re.findall(r"--hash=sha256:([0-9a-f]{64})", block)]}
        if marker:
            item["properties"].append({"name": "torqva:environment-marker", "value": marker})
        components.append(item)
    return {"bomFormat": "CycloneDX", "specVersion": "1.5", "version": 1,
            "metadata": {"component": {"type": "application", "name": "torqva-backend", "version": app_version}}, "components": components}


def build(out: Path, allow_dirty: bool) -> list:
    out = out.resolve()
    if out == REPO or REPO in out.parents:
        raise ReleaseError("--out must be outside the repository")
    if out.exists() and any(out.iterdir()):
        raise ReleaseError("--out must be empty or not exist, so that old files cannot join a release")
    dirty = bool(_run(["git", "status", "--porcelain"]).strip())
    if dirty and not allow_dirty:
        raise ReleaseError("the working tree has uncommitted changes; commit them, or pass --allow-dirty for a trial that is marked as such")
    ver = versions()
    out.mkdir(parents=True, exist_ok=True)

    def write(name: str, data: dict) -> None:
        (out / name).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n")

    epoch = os.environ.get("SOURCE_DATE_EPOCH")
    built = datetime.fromtimestamp(int(epoch), timezone.utc) if epoch else datetime.now(timezone.utc)
    write("release.json", {
        "versions": ver,
        "commit": _run(["git", "rev-parse", "HEAD"]).strip(),
        "dirty_tree": dirty,
        "built_utc": built.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tools": {"python": platform.python_version(), "node": _run(["node", "--version"]).strip(), "npm": _run(["npm", "--version"]).strip()},
        "base_images": sorted(set(re.findall(r"^FROM (\S+@sha256:[0-9a-f]{64})", _text("docker/app/Dockerfile"), re.MULTILINE))),
        "lock_sha256": {rel: _sha256(REPO / rel) for rel in LOCKS},
    })
    write("sbom-backend.cdx.json", python_sbom(_text("backend/requirements.lock"), ver["application"]))
    write("sbom-frontend.cdx.json", json.loads(_run(["npm", "sbom", "--omit=dev", "--package-lock-only", "--sbom-format", "cyclonedx"], cwd=REPO / "frontend")))
    if not dirty:                                       # git archive holds the commit, so it would not be the tree of a dirty build
        _run(["git", "archive", "--format=tar.gz", f"--prefix=torqva-{ver['application']}/", "-o", str(out / f"torqva-{ver['application']}-source.tar.gz"), "HEAD"])

    files = sorted(p for p in out.iterdir() if p.is_file())
    (out / "SHA256SUMS").write_text("".join(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n" for p in files), encoding="utf-8", newline="\n")
    return [p.name for p in files] + ["SHA256SUMS"]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", required=True, type=Path, help="an empty or new folder outside the repository")
    ap.add_argument("--allow-dirty", action="store_true", help="trial build from uncommitted changes; release.json says so")
    args = ap.parse_args()
    try:
        names = build(args.out, args.allow_dirty)
    except ReleaseError as e:
        print(f"release not built: {e}", file=sys.stderr)
        return 1
    print(f"written to {args.out}: {', '.join(names)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
