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

from torqva.access import security_log
from torqva.device.firmware.source_integrity import BOM, InvalidText, diff_files, normalise_text, paths_changed, prepare_text, structure_warnings, text_stats

SNAP_NAME = re.compile(r"^rev-(\d{6,})\.json$")
REPO_FIRMWARE = Path(__file__).resolve().parents[4] / "firmware"
EDIT_ROOTS = ("src", "include", "lib")                      # files under these folders are editable and part of the device build
READ_ONLY_ROOTS = ("test",)                                 # host unit tests: shown, never built into the device image
BUILD_FILES = ("platformio.ini", "tools/src_hash.py")      # copied from the repository, never edited by the operator
SOURCE_EXTS = {".c", ".cpp", ".h", ".hpp"}
HIDDEN = {"src/ota_pubkey.h"}                              # generated from the trusted release key at build time; not source
MAX_FILE_BYTES = 512 * 1024
MAX_OVERLAY_FILES = 200
SHRINK_MIN_BYTES = 2048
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
    parts = norm.split("/")
    if not norm or norm.startswith("/") or any(p in ("", ".", "..") or p.startswith(".") for p in parts) or ":" in norm or len(norm) > 160 or "\x00" in norm:
        security_log.note("file_refused", "firmware_studio", reason="unsafe_path")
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
    present = [ln.strip() for ln in lines[at + 1: last + 1] if ln.strip() and not ln.strip().startswith((";", "#"))]
    first = lines[at].split("=", 1)[1].strip()
    if first:
        present.insert(0, first)
    names = {p.split("@", 1)[0].strip().lower(): p for p in present}
    add: List[str] = []
    for d in deps:
        if d in present:
            continue                                                                  # already declared by the repository: no duplicate line
        clash = names.get(d.split("@", 1)[0].strip().lower())
        if clash is not None:
            raise StudioError("DEPENDENCY_CONFLICT", f"{d!r} is already declared by the repository's platformio.ini as {clash!r}: remove it from the declared libraries", 409)
        add.append(d)
    return "\n".join(lines[: last + 1] + [f"    {d}" for d in add] + lines[last + 1:])


def file_stats(data: bytes) -> Dict[str, Any]:
    """The integrity triple of one source file's bytes: size, line count (newlines + 1, as a code editor counts them) and SHA-256."""
    return {"bytes": len(data), "lines": data.count(b"\n") + 1, "sha256": hashlib.sha256(data).hexdigest()}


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
        self._init_revisions()

    # ------------------------------------------------------------------ persistence
    @staticmethod
    def _write_atomic(path: Path, data: bytes) -> None:
        """A temp file in the same folder, flushed and fsynced, then ``os.replace``: a crash leaves the old file or the new one, never half of either. A leftover temp file is ignored (and removed at start)."""
        tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
        try:
            with open(tmp, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except BaseException:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise

    def _persist(self, state: Dict[str, Any]) -> None:
        self._write_atomic(self.path, json.dumps(state, indent=1, sort_keys=True).encode("utf-8"))

    def _init_revisions(self) -> None:
        """Prepare the revision store: remove leftover temp files, and move snapshot files that no log entry refers to (a crash between the two writes, or a workspace file that
        was set aside) into ``orphaned/`` so they can neither be shown nor overwritten by a new revision with the same number."""
        self.rev_dir = self.root / "revisions"
        self.snapshot_problems: Dict[int, str] = {}
        self._snap_sig: Dict[int, Tuple[int, int]] = {}
        self._base_cache: Dict[str, Tuple[Tuple[int, int], str]] = {}
        try:
            self.rev_dir.mkdir(parents=True, exist_ok=True)
            for d in (self.root, self.rev_dir):
                for tmp in d.glob(".*.tmp"):
                    try:
                        tmp.unlink()
                    except OSError:
                        pass
            keep = {e["revision"] for e in self.state["log"] if isinstance(e, dict) and isinstance(e.get("revision"), int)}
            for p in self.rev_dir.glob("rev-*.json"):
                m = SNAP_NAME.match(p.name)
                if m and int(m.group(1)) not in keep:
                    orphan = self.rev_dir / "orphaned"
                    orphan.mkdir(exist_ok=True)
                    os.replace(p, orphan / p.name)
        except OSError as e:
            self.load_problem = (self.load_problem + " " if self.load_problem else "") + f"the revision store could not be prepared ({e})"

    def _snap_path(self, n: int) -> Path:
        return self.rev_dir / f"rev-{n:06d}.json"

    @staticmethod
    def _snap_digest(files: Dict[str, Optional[str]], deps: List[str], flags: List[str]) -> str:
        return hashlib.sha256(json.dumps({"files": files, "deps": deps, "flags": flags}, sort_keys=True).encode("utf-8")).hexdigest()

    def _commit(self, user: str, paths: List[str], what: str, *, files: Optional[Dict[str, Optional[str]]] = None, deps: Optional[List[str]] = None,
                flags: Optional[List[str]] = None) -> int:
        """The ONE place the workspace changes. The new state is built aside, its immutable revision snapshot and then ``workspace.json`` are written atomically, and only
        when both are on disk does the in-memory state change: a failed write leaves the workspace exactly as it was (no half-applied save, no revision gap)."""
        files = dict(self.state["files"]) if files is None else files
        deps = list(self.state["deps"]) if deps is None else deps
        flags = list(self.state["flags"]) if flags is None else flags
        rev = self.state["revision"] + 1
        entry = {"revision": rev, "at": self.wall(), "by": user, "what": what, "paths": paths[:20]}
        new_state = {"revision": rev, "files": files, "deps": deps, "flags": flags, "log": (self.state["log"] + [entry])[-MAX_REVISIONS:]}
        snap_path = self._snap_path(rev)
        doc = {"format": 1, **entry, "files": files, "deps": deps, "flags": flags, "digest": self._snap_digest(files, deps, flags)}
        self._write_atomic(snap_path, json.dumps(doc, indent=1, sort_keys=True).encode("utf-8"))
        try:
            self._persist(new_state)
        except BaseException:
            try:
                snap_path.unlink()
            except OSError:
                pass
            raise
        self.state.update(new_state)
        self._snap_sig.pop(rev, None)
        self.snapshot_problems.pop(rev, None)
        keep = {e["revision"] for e in self.state["log"]}
        try:
            for p in self.rev_dir.glob("rev-*.json"):
                m = SNAP_NAME.match(p.name)
                if m and int(m.group(1)) not in keep:
                    p.unlink()
                    self._snap_sig.pop(int(m.group(1)), None)
        except OSError:
            pass
        return rev

    # ------------------------------------------------------------------ the repository base
    @staticmethod
    def _base_candidate(rel: str) -> bool:
        parts = rel.split("/")
        return (len(parts) > 1 and parts[0] in EDIT_ROOTS + READ_ONLY_ROOTS and Path(rel).suffix.lower() in SOURCE_EXTS | {".json", ".md", ".txt"} and rel not in HIDDEN
                and not any(p.startswith(".") for p in parts))

    def _read_base(self, rel: str) -> Optional[str]:
        """The repository text of one file (LF-normalised), or None when it is not a shown repository file. Cached by (mtime_ns, size): an unchanged file is not read again."""
        if not self._base_candidate(rel):
            return None
        p = self.repo / rel
        try:
            st = p.stat()
        except OSError:
            return None
        if not p.is_file() or st.st_size > MAX_FILE_BYTES:
            return None
        key = (st.st_mtime_ns, st.st_size)
        hit = self._base_cache.get(rel)
        if hit is not None and hit[0] == key:
            return hit[1]
        try:
            text = normalise_text(p.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            return None
        self._base_cache[rel] = (key, text)
        return text

    def _base_files(self) -> Dict[str, str]:
        """Editable and read-only text files of the repository tree (path -> text)."""
        out: Dict[str, str] = {}
        for top in EDIT_ROOTS + READ_ONLY_ROOTS:
            base = self.repo / top
            if not base.is_dir():
                continue
            for p in sorted(base.rglob("*")):
                if p.is_file():
                    rel = p.relative_to(self.repo).as_posix()
                    text = self._read_base(rel)
                    if text is not None:
                        out[rel] = text
        for gone in set(self._base_cache) - set(out):
            del self._base_cache[gone]
        return out

    def _editable(self, rel: str) -> bool:
        """Is the file under an editable root (src, include, lib): part of the device build."""
        return rel.split("/", 1)[0] in EDIT_ROOTS

    def _offered_editable(self, rel: str) -> bool:
        """What the explorer offers as editable is exactly what save() accepts: a source file (.c .cpp .h .hpp) under an editable root. A library.json or README next to the sources is part of the
        build but shown read-only."""
        return self._editable(rel) and Path(rel).suffix.lower() in SOURCE_EXTS

    def _collapse(self, over: Dict[str, Optional[str]]) -> Dict[str, Optional[str]]:
        """Drop overlay entries that say nothing: an edit equal to the repository text, and the deletion of a file the repository does not have (a new file deleted again)."""
        return {rel: t for rel, t in over.items() if t != self._read_base(rel)}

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
                files.append({"path": rel, "editable": self._offered_editable(rel), "state": "deleted" if deleted else ("new" if rel not in base else "modified") if over and self._differs(rel, base) else "repository",
                              "size": len((self.state["files"][rel] if over and not deleted else base.get(rel, "")).encode("utf-8"))})
            return {"revision": self.state["revision"], "files": files, "deps": list(self.state["deps"]), "flags": list(self.state["flags"]), "build_files": list(self.build_files),
                    "load_problem": self.load_problem, "changed": self.changed_paths(base)}

    def _differs(self, rel: str, base: Optional[Dict[str, str]] = None) -> bool:
        cur = self.state["files"].get(rel)
        return cur != (base.get(rel) if base is not None else self._read_base(rel))

    def changed_paths(self, base: Optional[Dict[str, str]] = None) -> List[str]:
        return sorted(rel for rel in self.state["files"] if self._differs(rel, base))

    def read(self, rel: str) -> Dict[str, Any]:
        """One file's text with the identity of that text (bytes, lines, sha256 of the LF-normalised UTF-8)."""
        rel = safe_rel_path(rel)
        with self.lock:
            over = self.state["files"]
            if rel in over and over[rel] is not None:
                text, origin, editable = over[rel], "workspace", self._offered_editable(rel)
            elif rel in self.build_files:
                text, origin, editable = normalise_text((self.repo / rel).read_text(encoding="utf-8")), "repository", False
            else:
                text = self._read_base(rel)
                if text is None or (rel in over and over[rel] is None):
                    raise StudioError("NO_SUCH_FILE", f"{rel} does not exist", 404)
                origin, editable = "repository", self._offered_editable(rel)
            return {"path": rel, "text": text, "editable": editable, "origin": origin, **text_stats(text)}

    # ------------------------------------------------------------------ saving
    @staticmethod
    def _identity_problems(stats: Dict[str, Any], want_bytes: Optional[int], want_lines: Optional[int], want_sha: Optional[str]) -> List[str]:
        bad: List[str] = []
        if want_bytes is not None and want_bytes != stats["bytes"]:
            bad.append(f"{want_bytes} bytes were announced, {stats['bytes']} arrived")
        if want_lines is not None and want_lines != stats["lines"]:
            bad.append(f"{want_lines} lines were announced, {stats['lines']} arrived")
        if want_sha is not None and str(want_sha).lower() != stats["sha256"]:
            bad.append("the announced SHA-256 differs from the SHA-256 of the text that arrived")
        return bad

    def save(self, user: str, files: Dict[str, Optional[str]], expect_revision: Optional[int] = None, expect_bytes: Optional[Dict[str, int]] = None,
             allow_shrink: Optional[List[str]] = None, expect_lines: Optional[Dict[str, int]] = None, expect_sha256: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        """Store changed files (text) or deletions (None), all or none. The revision counts changes; a stale ``expect_revision`` (another tab saved first) is refused, never merged.

        What is stored is the LF-normalised text: CRLF and a lone CR become LF and a leading UTF-8 byte order mark is dropped (the reply names both: ``eol_converted``,
        ``bom_stripped``); NUL bytes and characters that are not UTF-8 are refused. ``expect_bytes`` / ``expect_lines`` / ``expect_sha256`` are what the sender holds for each
        file (of the same normalised text); any difference means the text arrived changed or incomplete (a build of a cut-off ``main.cpp`` fails at the link step with
        ``undefined reference to setup()``; seen 10 Dec 2026): 422 INCOMPLETE_TRANSFER, nothing saved. A save that would cut an existing file of 2 kB or more to less than half
        its size is refused until the sender names it in ``allow_shrink``. The reply carries bytes, lines and SHA-256 of every file as stored."""
        def want(d: Optional[Dict[str, Any]], raw: str, rel: str) -> Any:
            return None if not d else (d[raw] if raw in d else d.get(rel))
        with self.lock:
            if expect_revision is not None and expect_revision != self.state["revision"]:
                raise StudioError("STALE_REVISION", f"the workspace is at revision {self.state['revision']}, not {expect_revision}: another save came first; reload before saving", 409)
            if not files:
                raise StudioError("NOTHING_TO_SAVE", "no files were given")
            new_over = dict(self.state["files"])
            problems: List[str] = []
            seen: Dict[str, str] = {}
            stored: Dict[str, Dict[str, Any]] = {}
            stored_text: Dict[str, str] = {}
            bom_stripped: List[str] = []
            eol_converted: List[str] = []
            confirmed = set(allow_shrink or [])
            for raw, text in files.items():
                rel = safe_rel_path(raw)
                if rel in seen:
                    raise StudioError("DUPLICATE_PATH", f"{rel} was given twice ({seen[rel]!r} and {raw!r})")
                seen[rel] = raw
                if not self._editable(rel) or rel in HIDDEN:
                    raise StudioError("READ_ONLY", f"{rel} is not editable (only src/, include/ and lib/ are part of the device build; {', '.join(sorted(HIDDEN))} is generated from the trusted key)")
                if Path(rel).suffix.lower() not in SOURCE_EXTS:
                    raise StudioError("UNSUPPORTED_FILE", f"{rel}: only .c, .cpp, .h and .hpp source files can be edited")
                if text is None:
                    if rel == "src/main.cpp":
                        raise StudioError("REQUIRED_FILE", "src/main.cpp cannot be deleted")
                    new_over[rel] = None
                    continue
                try:
                    norm, had_bom, converted = prepare_text(text)
                except InvalidText as e:
                    raise StudioError(e.code, f"{rel}: {e.detail}", 422) from e
                if had_bom:
                    bom_stripped.append(rel)
                if converted:
                    eol_converted.append(rel)
                stats = text_stats(norm)
                if stats["bytes"] > MAX_FILE_BYTES:
                    raise StudioError("FILE_TOO_LARGE", f"{rel} is larger than {MAX_FILE_BYTES} bytes", 413)
                wb, wl, ws = want(expect_bytes, raw, rel), want(expect_lines, raw, rel), want(expect_sha256, raw, rel)
                bad = self._identity_problems(stats, wb, wl, ws)
                if bad and had_bom:                                                   # a sender that counted the BOM it sent is not a corrupted transfer
                    bad = self._identity_problems(text_stats(BOM + norm), wb, wl, ws)
                if bad:
                    raise StudioError("INCOMPLETE_TRANSFER", f"{rel}: {'; '.join(bad)}: nothing was saved; save again", 422)
                before = new_over[rel] if rel in new_over else self._read_base(rel)
                if before and len(before.encode("utf-8")) >= SHRINK_MIN_BYTES and stats["bytes"] * 2 < len(before.encode("utf-8")) and raw not in confirmed and rel not in confirmed:
                    raise StudioError("LARGE_SHRINK", f"{rel} would shrink from {len(before.encode('utf-8'))} to {stats['bytes']} bytes. If a large deletion is intended, confirm it; "
                                                      "if not, the editor text is incomplete and nothing was saved.", 409)
                problems += source_problems(rel, norm)
                new_over[rel] = norm
                stored[rel] = stats
                stored_text[rel] = norm
            if problems:
                raise StudioError("SOURCE_POLICY", "; ".join(problems))
            new_over = self._collapse(new_over)                                       # an edit back to the repository text is no overlay at all
            if len(new_over) > MAX_OVERLAY_FILES:
                raise StudioError("TOO_MANY_FILES", f"at most {MAX_OVERLAY_FILES} modified or new files")
            rev = self._commit(user, sorted(seen), "save", files=new_over)
            warnings = [f"{p}: the UTF-8 byte order mark was removed" for p in bom_stripped] + [f"{p}: line endings were converted to LF" for p in eol_converted]
            for p, t in stored_text.items():
                warnings += structure_warnings(p, t)                                  # advisory: a file that looks cut off is still saved (the operator may be mid-edit)
            return {"revision": rev, "changed": self.changed_paths(), "stored": stored, "bom_stripped": bom_stripped, "eol_converted": eol_converted, "warnings": warnings}

    def _check_revision(self, expect_revision: Optional[int]) -> None:
        if expect_revision is not None and expect_revision != self.state["revision"]:
            raise StudioError("STALE_REVISION", f"the workspace is at revision {self.state['revision']}, not {expect_revision}: another change came first; reload first", 409)

    def reset(self, user: str, rel: str, expect_revision: Optional[int] = None) -> Dict[str, Any]:
        rel = safe_rel_path(rel)
        with self.lock:
            self._check_revision(expect_revision)
            if rel not in self.state["files"]:
                raise StudioError("NOT_MODIFIED", f"{rel} matches the repository", 409)
            over = dict(self.state["files"])
            del over[rel]
            return {"revision": self._commit(user, [rel], "reset to the repository", files=over)}

    def set_config(self, user: str, deps: List[str], flags: List[str], expect_revision: Optional[int] = None) -> Dict[str, Any]:
        deps, flags = validate_deps(deps), validate_flags(flags)
        with self.lock:
            self._check_revision(expect_revision)
            if deps == self.state["deps"] and flags == self.state["flags"]:
                return {"revision": self.state["revision"], "deps": deps, "flags": flags}
            rev = self._commit(user, ["platformio configuration"], "dependencies / definitions", deps=deps, flags=flags)
            return {"revision": rev, "deps": deps, "flags": flags}

    # ------------------------------------------------------------------ revisions: every one keeps its content
    def _log_entry(self, n: int) -> Optional[Dict[str, Any]]:
        return next((e for e in self.state["log"] if e.get("revision") == n), None)

    def _load_snapshot(self, n: int) -> Dict[str, Any]:
        """The verified content of revision ``n`` (``files``, ``deps``, ``flags`` plus its log entry). Revision 0 is the repository itself. A snapshot file that is missing,
        unreadable or fails its digest is set aside (``.unreadable-<time>``), remembered, and reported as 410 SNAPSHOT_UNAVAILABLE: the tree and the other revisions are unaffected."""
        if n == 0:
            return {"revision": 0, "at": None, "by": None, "what": "the repository (no workspace changes)", "paths": [], "files": {}, "deps": [], "flags": []}
        entry = self._log_entry(n)
        if entry is None:
            raise StudioError("NO_SUCH_REVISION", f"revision {n} does not exist (only the last {MAX_REVISIONS} revisions are kept)", 404)
        p = self._snap_path(n)
        try:
            st = p.stat()
            doc = json.loads(p.read_bytes().decode("utf-8"))
            files, deps, flags = doc["files"], doc["deps"], doc["flags"]
            if (not isinstance(doc, dict) or doc.get("format") != 1 or doc.get("revision") != n or not isinstance(files, dict) or not isinstance(deps, list) or not isinstance(flags, list)
                    or any(not isinstance(k, str) or not (v is None or isinstance(v, str)) for k, v in files.items())):
                raise ValueError("not a revision snapshot")
            if doc.get("digest") != self._snap_digest(files, deps, flags):
                raise ValueError("its content does not match its digest")
            self._snap_sig[n] = (st.st_mtime_ns, st.st_size)
            return {**entry, "files": files, "deps": validate_deps(deps), "flags": validate_flags(flags)}
        except FileNotFoundError:
            problem = "its snapshot file is missing (a revision from before revisions kept their content)"
        except (OSError, ValueError, KeyError, TypeError, StudioError) as e:
            problem = f"its snapshot file is damaged ({e})"
            try:
                aside = p.with_name(f"{p.name}.unreadable-{int(self.wall())}")
                os.replace(p, aside)
                problem += f" and was set aside as {aside.name}"
            except OSError:
                pass
        self._snap_sig.pop(n, None)
        self.snapshot_problems[n] = problem
        raise StudioError("SNAPSHOT_UNAVAILABLE", f"revision {n} cannot be shown or restored: {problem}", 410)

    def _restorable(self, n: int) -> bool:
        if n == 0:
            return True
        try:
            st = self._snap_path(n).stat()
        except OSError:
            self.snapshot_problems.setdefault(n, "its snapshot file is missing")
            return False
        if self._snap_sig.get(n) == (st.st_mtime_ns, st.st_size):
            return True
        try:
            self._load_snapshot(n)
            return True
        except StudioError:
            return False

    def revisions(self) -> List[Dict[str, Any]]:
        with self.lock:
            return [{"revision": e["revision"], "at": e.get("at"), "by": e.get("by"), "what": e.get("what"), "paths": e.get("paths", []), "restorable": self._restorable(e["revision"])}
                    for e in reversed(self.state["log"])]

    def _effective(self, overlay: Dict[str, Optional[str]], rel: str) -> Optional[str]:
        """The text of ``rel`` under an overlay: the overlay's text, absent when the overlay deletes it, the repository's otherwise."""
        return overlay[rel] if rel in overlay else self._read_base(rel)

    def revision(self, n: int) -> Dict[str, Any]:
        """What revision ``n`` changed compared with the repository: per overlay file its stored identity and ``state`` (modified | new | deleted), plus deps and flags."""
        with self.lock:
            snap = self._load_snapshot(n)
            files: Dict[str, Any] = {}
            for rel, text in snap["files"].items():
                base = self._read_base(rel)
                if text is None:
                    if base is not None:
                        files[rel] = {"bytes": 0, "lines": 0, "sha256": None, "state": "deleted"}
                elif text != base:
                    files[rel] = {**text_stats(text), "state": "new" if base is None else "modified"}
            return {"revision": n, "at": snap["at"], "by": snap["by"], "what": snap["what"], "paths": snap["paths"], "deps": snap["deps"], "flags": snap["flags"], "files": dict(sorted(files.items()))}

    def revision_file(self, n: int, rel: str) -> Dict[str, Any]:
        rel = safe_rel_path(rel)
        with self.lock:
            snap = self._load_snapshot(n)
            text = self._effective(snap["files"], rel)
            if text is None:
                raise StudioError("NO_SUCH_FILE", f"{rel} does not exist in revision {n}", 404)
            return {"path": rel, "text": text, **text_stats(text)}

    def revision_diff(self, n: int, against: str = "current") -> Dict[str, Any]:
        """Line diff from revision ``n`` (old side) to ``against`` (new side: ``current`` or another revision number). ``added`` means the file exists only on the new side."""
        with self.lock:
            old = self._load_snapshot(n)
            if str(against) == "current":
                other_over, label, key = self.state["files"], "current", "current"
            else:
                try:
                    m = int(against)
                except (TypeError, ValueError) as e:
                    raise StudioError("BAD_REQUEST", "against must be 'current' or a revision number") from e
                other_over, label, key = self._load_snapshot(m)["files"], f"revision {m}", m
            out: Dict[str, Any] = {}
            for rel in sorted(set(old["files"]) | set(other_over)):
                a, b = self._effective(old["files"], rel), self._effective(other_over, rel)
                if a is None and b is None:
                    continue
                out[rel] = diff_files(a, b, f"a/{rel} (revision {n})", f"b/{rel} ({label})")
            return {"revision": n, "against": key, "files": out}

    def restore(self, user: str, n: int, expect_revision: Optional[int] = None) -> Dict[str, Any]:
        """Make the workspace (overlay, declared libraries, definitions) exactly what revision ``n`` was, as a NEW revision (history is never rewritten)."""
        with self.lock:
            self._check_revision(expect_revision)
            snap = self._load_snapshot(n)
            over: Dict[str, Optional[str]] = {}
            for raw, text in snap["files"].items():
                rel = safe_rel_path(raw)
                if not self._editable(rel) or Path(rel).suffix.lower() not in SOURCE_EXTS:
                    raise StudioError("SNAPSHOT_UNAVAILABLE", f"revision {n} holds {rel}, which this workspace does not accept", 410)
                if text is not None and len(text.encode("utf-8")) > MAX_FILE_BYTES:
                    raise StudioError("SNAPSHOT_UNAVAILABLE", f"revision {n} holds an oversized {rel}", 410)
                over[rel] = text
            over = self._collapse(over)
            touched = paths_changed(self.state["files"], over) + (["platformio configuration"] if (snap["deps"], snap["flags"]) != (self.state["deps"], self.state["flags"]) else [])
            rev = self._commit(user, touched, f"restore of revision {n}", files=over, deps=list(snap["deps"]), flags=list(snap["flags"]))
            return {"revision": rev, "changed": self.changed_paths(), "restored_from": n}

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
            changed = self.changed_paths(base)
            stored = {rel: file_stats(self.state["files"][rel].encode("utf-8")) for rel in changed if self.state["files"].get(rel) is not None}      # as the overlay holds them
            return {"revision": self.state["revision"], "files": files, "flags": list(self.state["flags"]), "overlay": overlay_digest, "changed": changed, "stored": stored,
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

    @staticmethod
    def verify_workspace(project_dir: Path, snap: Dict[str, Any], repo: Optional[Path] = None) -> Dict[str, Any]:
        """Read the materialised project back from disk and compare it with the snapshot. Returns ``{"workspace": {path: stats}`` for every changed file as written,
        ``"problems": [...]}``. A problem is a file that is missing or differs from the snapshot, a file under src/, lib/, include/ or tools/ that the snapshot does not
        contain (a stale file would be compiled), or, when ``repo`` is given, an unchanged file that differs from the repository."""
        want, problems = snap["files"], []
        changed = set(snap.get("changed") or [])
        generated = {"platformio.ini", "src/ota_pubkey.h"}
        for rel, data in want.items():
            p = project_dir / rel
            try:
                have = p.read_bytes()
            except OSError:
                problems.append(f"{rel}: missing from the build workspace")
                continue
            if have != data:
                problems.append(f"{rel}: the build workspace holds {len(have)} bytes (sha256 {hashlib.sha256(have).hexdigest()[:12]}), the snapshot {len(data)} bytes (sha256 {hashlib.sha256(data).hexdigest()[:12]})")
            elif repo is not None and rel not in changed and rel not in generated and (Path(repo) / rel).is_file():
                ref = (Path(repo) / rel).read_bytes().replace(b"\r\n", b"\n").decode("utf-8", errors="replace").encode("utf-8")
                if ref != have:
                    problems.append(f"{rel}: an unchanged file differs from the repository")
        for top in ("src", "lib", "include", "tools"):
            base = project_dir / top
            for p in sorted(base.rglob("*")) if base.is_dir() else []:
                rel = p.relative_to(project_dir).as_posix()
                if p.is_file() and rel not in want:
                    problems.append(f"{rel}: a stale file that is not part of the snapshot is in the build workspace")
        workspace: Dict[str, Any] = {}
        for rel in changed:
            if rel in want and (project_dir / rel).is_file():
                workspace[rel] = file_stats((project_dir / rel).read_bytes())
        return {"workspace": workspace, "problems": problems}
