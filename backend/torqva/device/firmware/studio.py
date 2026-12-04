"""Firmware Studio workspace: the editable view of the TORQVA firmware project, without a second copy of the repository.

The repository's ``firmware/`` tree is the base. What an operator edits in the browser is stored as an OVERLAY (``<firmware dir>/studio/workspace.json``: changed or new
files, the declared library dependencies and compiler definitions, and a revision log). Nothing here writes into the git working tree. A build takes a SNAPSHOT
(base + overlay, immutable once taken), materialises it into a per-environment project directory and compiles that; the snapshot hash is the same fingerprint the
firmware stamps into itself (``tools/src_hash.py`` -> ``TORQVA_SRC_HASH`` -> the device's ``cfgx.src``), so the identity of what runs on the board can be compared
with the source that was built.

Trust boundary: the PlatformIO configuration is never user text. ``platformio.ini`` and ``tools/`` come from the repository (a build script runs on the host); the operator
edits only validated registry library specs and ``-DNAME[=value]`` definitions, which are merged into a generated configuration with no scripts and no ``!`` commands.
Source text is scanned for the few constructs that could read host files into an image (``.incbin``, absolute or parent-relative includes).
"""
from __future__ import annotations

import hashlib
import json
import os
import posixpath
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO_FIRMWARE = Path(__file__).resolve().parents[4] / "firmware"
EDIT_ROOTS = ("src", "include", "lib")                      # files under these folders are editable and part of the device build
READ_ONLY_ROOTS = ("test",)                                 # host unit tests: shown, never built into the device image
BUILD_FILES = ("platformio.ini", "tools/src_hash.py")      # copied from the repository, never edited by the operator
SOURCE_EXTS = {".c", ".cpp", ".h", ".hpp"}
HIDDEN = {"src/ota_pubkey.h"}                              # generated from the trusted release key at build time; not source
MAX_FILE_BYTES = 512 * 1024
MAX_OVERLAY_FILES = 200
MAX_REVISIONS = 200
LIB_SPEC = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}/[A-Za-z0-9][A-Za-z0-9_.-]{0,63}(@[\^~<>=!0-9A-Za-z_.,* -]{1,40})?$")      # owner/name[@version]: registry libraries only, never a URL or a path
DEFINE = re.compile(r"^-D[A-Z_][A-Z0-9_]{0,47}(=(-?[0-9]{1,9}|\\?\"[A-Za-z0-9_. -]{0,64}\\?\"))?$")
FORBIDDEN_DEFINES = {"-DTORQVA_FW_VERSION", "-DTORQVA_SRC_HASH", "-DTORQVA_OTA_LED_BENCH", "-DTORQVA_CONTROL_ENABLED", "-DTORQVA_TRANSPORT_SECURED", "-DTORQVA_DEVICE_ID"}
INCBIN = re.compile(r"\.incbin|\bincbin\b", re.IGNORECASE)
INCLUDE = re.compile(r'^\s*#\s*(?:include|include_next)\s*([<"])([^>"\n]*)[>"]', re.MULTILINE)


class StudioError(Exception):
    def __init__(self, code: str, detail: str, status: int = 400):
        super().__init__(detail)
        self.code, self.detail, self.status = code, detail, status


def safe_rel_path(raw: str) -> str:
    norm = str(raw).replace("\\", "/").strip()
    if norm.startswith("/"):
        raise StudioError("BAD_PATH", f"unsafe relative path: {raw!r}")
    parts = norm.split("/")
    if not norm or any(p in ("", ".", "..") or p.startswith(".") for p in parts) or ":" in norm or len(norm) > 160 or "\x00" in norm:
        raise StudioError("BAD_PATH", f"unsafe relative path: {raw!r}")
    return norm


def source_problems(path: str, text: str) -> List[str]:
    """Constructs that could pull host files into an image: ``.incbin``, an absolute include, and an include that climbs out of the project folder. Not a sandbox: it
    narrows what an edited source file can do at build time. (Includes of the form ../x inside the project are normal and allowed.)"""
    out: List[str] = []
    if INCBIN.search(text):
        out.append(f"{path}: .incbin would embed a host file in the image")
    for quote, target in INCLUDE.findall(text):
        t = target.replace("\\", "/").strip()
        if re.match(r"^([A-Za-z]:|/)", t):
            out.append(f"{path}: the include {t!r} is an absolute path")
        elif quote == "<" and ".." in t.split("/"):
            out.append(f"{path}: the include <{t}> climbs out of the include path")
        elif quote == '"' and posixpath.normpath(posixpath.join(posixpath.dirname(path), t)).startswith(".."):
            out.append(f"{path}: the include {t!r} leaves the project folder")
    return out


def validate_deps(deps: List[str]) -> List[str]:
    clean: List[str] = []
    for d in deps:
        d = str(d).strip()
        if not d:
            continue
        if not LIB_SPEC.match(d):
            raise StudioError("BAD_DEPENDENCY", f"{d!r} is not a registry library as owner/name[@version] (URLs, git sources and paths are not accepted)")
        if d not in clean:
            clean.append(d)
    if len(clean) > 24:
        raise StudioError("TOO_MANY_DEPENDENCIES", "at most 24 declared libraries")
    return clean


def validate_flags(flags: List[str]) -> List[str]:
    clean: List[str] = []
    for f in flags:
        f = str(f).strip()
        if not f:
            continue
        if not DEFINE.match(f) or f.split("=", 1)[0] in FORBIDDEN_DEFINES:
            raise StudioError("BAD_DEFINE", f"{f!r} is not accepted: only -DNAME or -DNAME=value definitions, and never the version, the identity or a protection setting")
        if f not in clean:
            clean.append(f)
    if len(clean) > 24:
        raise StudioError("TOO_MANY_DEFINES", "at most 24 compiler definitions")
    return clean


def extend_lib_deps(ini: str, deps: List[str], section: str = "env:esp32s3") -> str:
    """Append library specs to the ``lib_deps`` block of one section, keeping the repository's own entries. Raises when the section or its block is missing."""
    if not deps:
        return ini
    lines = ini.split("\n")
    try:
        start = lines.index(f"[{section}]")
    except ValueError as e:
        raise StudioError("BAD_PROJECT", f"platformio.ini has no [{section}] section") from e
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("[")), len(lines))
    at = next((i for i in range(start + 1, end) if re.match(r"^lib_deps\s*=", lines[i])), None)
    if at is None:
        raise StudioError("BAD_PROJECT", f"[{section}] has no lib_deps block to extend")
    last = at
    while last + 1 < end and lines[last + 1][:1] in (" ", "\t") and lines[last + 1].strip():
        last += 1
    return "\n".join(lines[: last + 1] + [f"    {d}" for d in deps if d not in ini] + lines[last + 1:])


def compute_src_hash(project_dir: Path) -> str:
    """The firmware's own source fingerprint of a materialised project: the project's real ``tools/src_hash.py`` is executed against a stub build environment, so the value
    is what the build stamps (and what the board later reports as ``cfgx.src``) by construction, on this operating system."""
    script = project_dir / "tools" / "src_hash.py"
    captured: Dict[str, Any] = {}

    class _Env:
        def subst(self, _s: str) -> str:
            return str(project_dir)

        def Append(self, **kw: Any) -> None:                       # noqa: N802 - SCons name
            captured.update(kw)

        def StringifyMacro(self, v: str) -> str:                    # noqa: N802
            return v

    code = compile(script.read_text(encoding="utf-8"), str(script), "exec")
    exec(code, {"Import": lambda *_a, **_k: None, "env": _Env(), "__name__": "src_hash"})      # noqa: S102 - the repository's own, identity-checked script
    for k, v in captured.get("CPPDEFINES", []):
        if k == "TORQVA_SRC_HASH":
            return str(v)
    raise StudioError("NO_HASH", "tools/src_hash.py did not produce a source fingerprint", 500)


def public_key_header(pem: bytes) -> str:
    """The firmware header for a release PUBLIC key (same text as scripts/build/sign_firmware.py export-header). A private key is refused."""
    if b"PRIVATE" in pem:
        raise StudioError("UNSAFE_KEY", "refusing to place a private key in a firmware build", 500)
    body = "\n".join(f'    "{ln}\\n"' for ln in pem.decode().strip().splitlines())
    return ("// Generated by the Firmware Studio from the trusted release PUBLIC key (not a secret).\n"
            f"#pragma once\nstatic const char TORQVA_OTA_PUBKEY_PEM[] =\n{body};\n")


class Studio:
    def __init__(self, root: Path, repo_firmware: Path = REPO_FIRMWARE, public_key_path: Optional[str] = None, wall=time.time, *, build_files: Tuple[str, ...] = BUILD_FILES,
                 trusted_key: bool = True, deps_section: Optional[str] = "env:esp32s3"):
        """``build_files``: repository files a build needs that the operator never edits. ``trusted_key``: the image is OTA-capable TORQVA firmware (it needs the release
        public key); an experiment image is not. ``deps_section``: the platformio.ini section whose lib_deps block declared libraries extend (None: not supported)."""
        self.root = Path(root)
        self.repo = Path(repo_firmware)
        self.public_key_path = public_key_path
        self.wall = wall
        self.build_files, self.trusted_key, self.deps_section = tuple(build_files), trusted_key, deps_section
        self.lock = threading.RLock()
        self.path = self.root / "workspace.json"
        self.load_problem = ""
        self.state: Dict[str, Any] = {"revision": 0, "files": {}, "deps": [], "flags": [], "log": []}
        self.root.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if not isinstance(raw, dict) or not isinstance(raw.get("files"), dict) or not isinstance(raw.get("revision"), int):
                    raise ValueError("not a workspace file")
                self.state.update({"revision": raw["revision"], "files": {str(k): v for k, v in raw["files"].items() if v is None or isinstance(v, str)},
                                   "deps": validate_deps(raw.get("deps", [])), "flags": validate_flags(raw.get("flags", [])), "log": list(raw.get("log", []))[-MAX_REVISIONS:]})
            except (ValueError, OSError, StudioError) as e:
                aside = self.path.with_name(f"workspace.json.unreadable-{int(self.wall())}")
                try:
                    os.replace(self.path, aside)
                    self.load_problem = f"the saved workspace could not be read ({e}); it was set aside as {aside.name} and the repository sources are shown"
                except OSError:
                    self.load_problem = f"the saved workspace could not be read ({e}) and could not be set aside"

    # ------------------------------------------------------------------ persistence
    def _save(self) -> None:
        data = json.dumps(self.state, indent=1, sort_keys=True).encode("utf-8")
        tmp = self.path.with_name(f".workspace.{secrets.token_hex(4)}.tmp")
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)

    # ------------------------------------------------------------------ the repository base
    def _base_files(self) -> Dict[str, str]:
        """Editable and read-only text files of the repository tree (path -> text)."""
        out: Dict[str, str] = {}
        for top in EDIT_ROOTS + READ_ONLY_ROOTS:
            base = self.repo / top
            if not base.is_dir():
                continue
            for p in sorted(base.rglob("*")):
                if p.is_file() and p.suffix.lower() in SOURCE_EXTS | {".json", ".md", ".txt"}:
                    rel = p.relative_to(self.repo).as_posix()
                    if rel in HIDDEN or any(part.startswith(".") for part in rel.split("/")):
                        continue
                    if p.stat().st_size <= MAX_FILE_BYTES:
                        out[rel] = p.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
        return out

    def _editable(self, rel: str) -> bool:
        return rel.split("/", 1)[0] in EDIT_ROOTS

    # ------------------------------------------------------------------ the explorer
    def tree(self) -> Dict[str, Any]:
        with self.lock:
            base = self._base_files()
            files = []
            for rel in sorted(set(base) | set(self.state["files"])):
                over = rel in self.state["files"]
                deleted = over and self.state["files"][rel] is None
                if rel not in base and deleted:
                    continue
                files.append({"path": rel, "editable": self._editable(rel), "state": "deleted" if deleted else ("new" if rel not in base else "modified") if over and self._differs(rel, base) else "repository",
                              "size": len((self.state["files"][rel] if over and not deleted else base.get(rel, "")).encode("utf-8"))})
            return {"revision": self.state["revision"], "files": files, "deps": list(self.state["deps"]), "flags": list(self.state["flags"]), "build_files": list(self.build_files),
                    "load_problem": self.load_problem, "changed": self.changed_paths(base)}

    def _differs(self, rel: str, base: Dict[str, str]) -> bool:
        cur = self.state["files"].get(rel)
        return cur != base.get(rel)

    def changed_paths(self, base: Optional[Dict[str, str]] = None) -> List[str]:
        base = base if base is not None else self._base_files()
        return sorted(rel for rel in self.state["files"] if self._differs(rel, base))

    def read(self, rel: str) -> Dict[str, Any]:
        rel = safe_rel_path(rel)
        with self.lock:
            if rel in self.state["files"] and self.state["files"][rel] is not None:
                return {"path": rel, "text": self.state["files"][rel], "editable": self._editable(rel), "origin": "workspace"}
            if rel in self.build_files:
                p = self.repo / rel
                return {"path": rel, "text": p.read_text(encoding="utf-8").replace("\r\n", "\n"), "editable": False, "origin": "repository"}
            base = self._base_files()
            if rel not in base or (rel in self.state["files"] and self.state["files"][rel] is None):
                raise StudioError("NO_SUCH_FILE", f"{rel} does not exist", 404)
            return {"path": rel, "text": base[rel], "editable": self._editable(rel), "origin": "repository"}

    # ------------------------------------------------------------------ saving
    def save(self, user: str, files: Dict[str, Optional[str]], expect_revision: Optional[int] = None) -> Dict[str, Any]:
        """Store changed files (text) or deletions (None). The revision counts saves; a stale ``expect_revision`` (another tab saved first) is refused, never merged."""
        with self.lock:
            if expect_revision is not None and expect_revision != self.state["revision"]:
                raise StudioError("STALE_REVISION", f"the workspace is at revision {self.state['revision']}, not {expect_revision}: another save came first; reload before saving", 409)
            if not files:
                raise StudioError("NOTHING_TO_SAVE", "no files were given")
            base = self._base_files()
            new_over = dict(self.state["files"])
            problems: List[str] = []
            for raw, text in files.items():
                rel = safe_rel_path(raw)
                if not self._editable(rel):
                    raise StudioError("READ_ONLY", f"{rel} is not editable (only src/, include/ and lib/ are part of the device build)")
                if Path(rel).suffix.lower() not in SOURCE_EXTS:
                    raise StudioError("UNSUPPORTED_FILE", f"{rel}: only .c, .cpp, .h and .hpp source files can be edited")
                if text is None:
                    if rel in base and rel.startswith("src/main.cpp"):
                        raise StudioError("REQUIRED_FILE", "src/main.cpp cannot be deleted")
                    new_over[rel] = None
                    continue
                if len(text.encode("utf-8")) > MAX_FILE_BYTES:
                    raise StudioError("FILE_TOO_LARGE", f"{rel} is larger than {MAX_FILE_BYTES} bytes", 413)
                problems += source_problems(rel, text)
                new_over[rel] = text.replace("\r\n", "\n")
            if problems:
                raise StudioError("SOURCE_POLICY", "; ".join(problems))
            for rel in [r for r, t in new_over.items() if r in base and t == base[r]]:
                del new_over[rel]                                                   # an edit back to the repository text is no overlay at all
            if len(new_over) > MAX_OVERLAY_FILES:
                raise StudioError("TOO_MANY_FILES", f"at most {MAX_OVERLAY_FILES} modified or new files")
            changed = sorted({safe_rel_path(r) for r in files})
            self.state["files"] = new_over
            self.state["revision"] += 1
            self._log(user, changed, "save")
            self._save()
            return {"revision": self.state["revision"], "changed": self.changed_paths(base)}

    def reset(self, user: str, rel: str) -> Dict[str, Any]:
        rel = safe_rel_path(rel)
        with self.lock:
            if rel not in self.state["files"]:
                raise StudioError("NOT_MODIFIED", f"{rel} matches the repository", 409)
            del self.state["files"][rel]
            self.state["revision"] += 1
            self._log(user, [rel], "reset to the repository")
            self._save()
            return {"revision": self.state["revision"]}

    def set_config(self, user: str, deps: List[str], flags: List[str]) -> Dict[str, Any]:
        deps, flags = validate_deps(deps), validate_flags(flags)
        with self.lock:
            if deps == self.state["deps"] and flags == self.state["flags"]:
                return {"revision": self.state["revision"], "deps": deps, "flags": flags}
            self.state["deps"], self.state["flags"] = deps, flags
            self.state["revision"] += 1
            self._log(user, ["platformio configuration"], "dependencies / definitions")
            self._save()
            return {"revision": self.state["revision"], "deps": deps, "flags": flags}

    def _log(self, user: str, paths: List[str], what: str) -> None:
        self.state["log"] = (self.state["log"] + [{"revision": self.state["revision"], "at": self.wall(), "by": user, "what": what, "paths": paths[:20]}])[-MAX_REVISIONS:]

    def revisions(self) -> List[Dict[str, Any]]:
        with self.lock:
            return list(reversed(self.state["log"]))

    # ------------------------------------------------------------------ snapshot and materialisation
    def snapshot(self) -> Dict[str, Any]:
        """An immutable copy of everything a build uses: {path -> bytes}, plus the revision and the overlay's own digest."""
        with self.lock:
            base = self._base_files()
            files: Dict[str, bytes] = {}
            for rel in self.build_files:
                files[rel] = (self.repo / rel).read_bytes().replace(b"\r\n", b"\n")
            for rel, text in base.items():
                if self._editable(rel) and Path(rel).suffix.lower() in SOURCE_EXTS | {".json", ".md", ".txt"}:
                    files[rel] = text.encode("utf-8")
            for rel, text in self.state["files"].items():
                if text is None:
                    files.pop(rel, None)
                else:
                    files[rel] = text.encode("utf-8")
            problems: List[str] = []
            for rel, data in files.items():
                if rel.startswith(EDIT_ROOTS) and Path(rel).suffix.lower() in SOURCE_EXTS:
                    problems += source_problems(rel, data.decode("utf-8", errors="replace"))
            if problems:
                raise StudioError("SOURCE_POLICY", "; ".join(problems))
            if self.state["deps"]:
                if not self.deps_section:
                    raise StudioError("NO_DEPENDENCIES", "this project does not support declared libraries")
                files["platformio.ini"] = extend_lib_deps(files["platformio.ini"].decode("utf-8"), self.state["deps"], self.deps_section).encode("utf-8")
            if self.state["flags"]:
                # The definitions reach the compiler through the environment, but the firmware's source fingerprint covers platformio.ini: a comment line carries them, so a
                # changed definition is a changed build (a new fingerprint, a new version) and the board reports exactly what it was built with.
                ini = files["platformio.ini"].decode("utf-8").rstrip("\n")
                files["platformio.ini"] = f"{ini}\n; operator build definitions: {' '.join(self.state['flags'])}\n".encode("utf-8")
            header = self._pubkey_header() if self.trusted_key else None
            if header is not None:
                files["src/ota_pubkey.h"] = header
            overlay_digest = hashlib.sha256(json.dumps({"f": self.state["files"], "d": self.state["deps"], "x": self.state["flags"]}, sort_keys=True).encode()).hexdigest()[:12]
            return {"revision": self.state["revision"], "files": files, "flags": list(self.state["flags"]), "overlay": overlay_digest, "changed": self.changed_paths(base),
                    "deps": list(self.state["deps"]), "trusted_key_header": header is not None}

    def _pubkey_header(self) -> Optional[bytes]:
        """The device must trust the key the backend verifies with. Without a configured key the repository's own (git-ignored) header is used, or the build has none."""
        if self.public_key_path and Path(self.public_key_path).exists():
            return public_key_header(Path(self.public_key_path).read_bytes()).encode("utf-8")
        local = self.repo / "src" / "ota_pubkey.h"
        return local.read_bytes() if local.exists() else None

    @staticmethod
    def materialise(project_dir: Path, snap: Dict[str, Any]) -> Tuple[int, int]:
        """Make ``project_dir`` equal to the snapshot, rewriting only files whose content changed (untouched files keep their timestamps, so the build is incremental) and
        removing source files that are no longer part of it. The build's own ``.pio`` folder is never touched. Returns (written, removed)."""
        project_dir.mkdir(parents=True, exist_ok=True)
        want = snap["files"]
        written = removed = 0
        for rel, data in want.items():
            dest = project_dir / rel
            if dest.exists() and dest.read_bytes() == data:
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            written += 1
        for top in ("src", "lib", "include", "tools"):
            for p in sorted((project_dir / top).rglob("*"), reverse=True) if (project_dir / top).is_dir() else []:
                rel = p.relative_to(project_dir).as_posix()
                if p.is_file() and rel not in want:
                    p.unlink()
                    removed += 1
                elif p.is_dir() and not any(p.iterdir()):
                    p.rmdir()
        return written, removed
