#!/usr/bin/env python3
"""TORQVA repository integrity check (stdlib only, fully static, deterministic).

It reads source text and ASTs. It never imports project code, never starts the backend and never touches `backend/data`, serial ports or the network.

    python scripts/check_repo_integrity.py                 # every check, exit 1 on any error
    python scripts/check_repo_integrity.py --check docs_links --check retired_identifiers
    python scripts/check_repo_integrity.py --json          # machine-readable findings
    python scripts/check_repo_integrity.py --root <worktree> --allowlist scripts/integrity_allowlist.json   # audit another checkout

Severity: `error` fails the run. `review` is a candidate for a human decision and never fails it (the check cannot know intent).
Exceptions live in `scripts/integrity_allowlist.json`; every entry needs a non-empty `reason`, and an entry that no longer matches anything is reported
as stale so the list cannot rot. The policy is `docs/architecture/NO_LEGACY_POLICY.md`.
"""
from __future__ import annotations

import argparse
import ast
import collections
import functools
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set, Tuple

HERE = Path(__file__).resolve().parent

# --------------------------------------------------------------------------------------------------------------------------- rules
# Exact identifiers of architecture that was removed. A hit in a non-exempt file means the removed thing came back (or a doc still describes it).
# Generic words ("interlock", "e-stop", "legacy") are deliberately NOT here: production code legitimately contains them (simulation, Copilot refusal
# patterns, wire-compatibility names) and a word list cannot tell those apart from a regression.
RETIRED_IDENTIFIERS: Dict[str, str] = {
    "control_blockers": "the motion-blocker list was removed with the interlock architecture",
    "ESTOP_LATCHED": "the E-stop latch state does not exist; the device reports EMERGENCY_STOP only as a wire-compatible safety state",
    "EMERGENCY_STOP_LATCHED": "duplicate protective-trip latch representation, removed",
    "TORQVA_ESTOP_INPUT_WIRED": "build flag removed: no E-stop input is configured",
    "TORQVA_LIMITS_APPROVED": "build flag removed with the limits-approval gate",
    "ESTOP_INPUT_NOT_VERIFIED": "start-gate reason removed with the E-stop input",
    "LIMITS_NOT_APPROVED": "start-gate reason removed with the limits-approval gate",
    "commands/reset-estop": "simulation-only route removed; it force-cleared a simulated latch",
    "_hardware_control_enabled": "literal `return True` stub removed",
    "isOverrideActive": "constant-false display override removed",
    "TORQVA_FORCE_UNLOCK": "retired flag that relaxed nothing",
    "torqva.commissioning": "module removed; operating limits live in torqva.safety.device_config.OperatingConfigManager",
    "bridge.commissioning": "attribute renamed to DeviceBridge.operating_config",
    "torqva.legacy": "package renamed to torqva.incident_pipeline",
    "torqva/legacy": "package renamed to torqva/incident_pipeline",
    "DeviceGateway": "gateway class removed; SimulationService.gateway was hard-wired to None",
    "self.commissioning": "attribute renamed to operating_config",
    "Mode.HARDWARE": "the supervisor's hardware mode was unreachable and was removed; physical commands do not pass through the supervisor",
    "hardware_control_enabled": "supervisor-context flag of the removed hardware mode (the device reports physical_control_enabled)",
    "hardware_validated_tests": "limit of the removed supervisor hardware mode",
    "device/test/run": "duplicate of the Diagnostic Workflow physical run; removed",
    "physical_control_approved": "approval flag for manual physical control removed; an authenticated operator is the authority",
    "TORQVA_DIRECT_MODE": "retired variable: direct manual control is the only architecture",
    "TORQVA_REMOVE_BLOCKERS": "retired variable: there are no motion blockers to remove",
    "E-stop function was tested": "retired lab checklist item: this rig has no E-stop input, so no procedure asks whether it was tested",
}

# Paths whose job is to record history or to assert the absence of retired things. Each needs a reason (reported with --explain).
EXEMPT_FROM_RETIRED_IDENTIFIERS: List[Tuple[str, str]] = [
    ("docs/history/**", "retired documents kept as a record"),
    ("docs/reports/**", "dated reports and measurements; also Copilot retrieval ground truth"),
    ("docs/eval/**", "frozen evaluation artifacts"),
    ("backend/tests/**", "tests hold negative assertions that a retired thing stays absent"),
    ("frontend/src/tests/**", "tests hold negative assertions that a retired thing stays absent"),
    ("frontend/e2e/**", "end-to-end checks hold negative assertions"),
    ("scripts/check_repo_integrity.py", "defines the rules"),
    ("scripts/integrity_allowlist.json", "defines the exceptions"),
    ("docs/architecture/NO_LEGACY_POLICY.md", "names what is retired"),
    ("docs/architecture/COMPATIBILITY_REGISTER.md", "names what is retained for compatibility"),
    ("AGENTS.md", "names what is retired"),
]

# Directories that are historical records, not living documentation (markdown links there are not checked).
HISTORICAL_DOC_GLOBS = ["docs/history/**", "docs/reports/**", "docs/eval/**"]

# Architecture boundaries: (importer glob, forbidden module prefix, why). Checked on every import statement, including function-local ones.
BOUNDARIES: List[Tuple[str, str, str]] = [
    ("backend/torqva/control/**", "torqva.incident_pipeline", "manual physical control must not route through the simulation incident pipeline"),
    ("backend/torqva/control/**", "torqva.analysis.pipeline", "manual physical control must not route through the analysis pipeline"),
    ("backend/torqva/device/**", "torqva.incident_pipeline", "the device layer must not depend on the simulation incident pipeline"),
    ("backend/torqva/device/**", "torqva.simulation", "the device layer must not depend on the simulator"),
    ("backend/torqva/safety/**", "torqva.incident_pipeline", "equipment protections must not depend on the simulation incident pipeline"),
    ("backend/torqva/safety/**", "torqva.simulation", "equipment protections must not depend on the simulator"),
    ("backend/torqva/intelligence/copilot*.py", "torqva.control", "the Copilot answers questions; it must not import command submission"),
    ("backend/torqva/intelligence/copilot*.py", "torqva.device.serial_bridge", "the Copilot answers questions; it must not import the device bridge"),
    ("backend/torqva/edge_ai/**", "torqva.control", "Edge AI evidence code must not import command submission"),
    ("backend/torqva/api/device_routes.py", "torqva.incident_pipeline", "the physical command routes must not route through the simulation incident pipeline"),
    ("backend/torqva/api/device_routes.py", "torqva.simulation", "the physical command routes must not depend on the simulator"),
]

SECRET_PATTERNS: List[Tuple[str, "re.Pattern[str]"]] = [
    ("private key block", re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |ENCRYPTED )?PRIVATE KEY-----")),
    ("AWS access key id", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("GitHub token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b")),
    ("Anthropic/OpenAI style key", re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_\-]{32,}\b")),
    ("Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{20,}\b")),
]
SECRET_FILE_NAMES = re.compile(r"(^|/)(\.env(\.[a-z]+)?|id_rsa|id_ed25519|.*\.pem|.*\.p12|.*\.pfx|.*\.jks)$", re.I)
# Distribution names whose import name differs (used only by the report-only requirements check).
# Requirements that no project file imports because a tool loads them. Each needs the reason, so the "listed but never imported" review item stays meaningful.
LOADED_BY_TOOLING = {
    "uvicorn": "the ASGI server: started as `python -m uvicorn main:app` (backend/main.py, scripts/development/dev.mjs)",
    "websockets": "the WebSocket protocol implementation uvicorn loads for the @websocket routes (backend/torqva/api/device_routes.py)",
    "httpx": "the client behind starlette.testclient.TestClient, which most backend tests use",
    "python-multipart": "the form parser FastAPI loads for Form()/File() parameters (backend/torqva/api/firmware_routes.py)",
    "opentelemetry-api": "an upper bound on a transitive dependency of fastapi, not an import: fastapi 0.165.1 calls its get_logger() positionally and 1.46.0 made those arguments keyword-only (see the comment in backend/requirements.txt)",
}
DIST_IMPORT_NAMES = {"pyserial": "serial", "python-multipart": "multipart", "scikit-learn": "sklearn", "pillow": "pil", "pyyaml": "yaml"}
PRIVATE_DATA_PATTERNS = ["backend/data/**", "graphify-out/**", "**/.env*", "**/*.key"]
GENERATED_PATTERNS = ["**/node_modules/**", "**/__pycache__/**", "**/*.pyc", "frontend/dist/**", "firmware/.pio/**", "**/.pytest_cache/**", "graphify-out/**"]
TEXT_SUFFIXES = {".py", ".js", ".jsx", ".mjs", ".ts", ".tsx", ".json", ".md", ".css", ".html", ".ini", ".yml", ".yaml", ".toml", ".txt", ".cpp", ".h", ".hpp", ".c", ".cfg", ".csv", ".sh", ".ps1"}
MAX_TEXT_BYTES = 2_000_000


class Finding:
    def __init__(self, check: str, severity: str, path: str, line: int, message: str):
        self.check, self.severity, self.path, self.line, self.message = check, severity, path, line, message

    def as_dict(self) -> dict:
        return {"check": self.check, "severity": self.severity, "path": self.path, "line": self.line, "message": self.message}

    def __str__(self) -> str:
        where = f"{self.path}:{self.line}" if self.line else self.path
        return f"[{self.severity.upper():6}] {self.check}: {where}: {self.message}"


# --------------------------------------------------------------------------------------------------------------------------- repo access
class Repo:
    def __init__(self, root: Path):
        self.root = root.resolve()
        out = subprocess.run(["git", "-C", str(self.root), "ls-files", "-z"], capture_output=True, text=True, encoding="utf-8", errors="replace")
        if out.returncode != 0:
            raise SystemExit(f"not a git checkout: {self.root}")
        self.tracked: List[str] = sorted(f for f in out.stdout.split("\0") if f and (self.root / f).exists())
        self.tracked_set: Set[str] = set(self.tracked)
        self.tracked_dirs: Set[str] = {str(p).replace("\\", "/") for f in self.tracked for p in Path(f).parents if str(p) != "."}
        # The source the rules read is what a commit would contain: tracked files plus files that exist and are not git-ignored, so a new module that was never
        # `git add`ed is checked too. Private data, credentials, build output and caches stay out: .gitignore does that, and the patterns below do it again in case a
        # checkout forgot to ignore them. A reference *to* a file (docs_links) still needs it tracked, because a clean checkout would not have the untracked one.
        more = subprocess.run(["git", "-C", str(self.root), "ls-files", "-z", "--others", "--exclude-standard"], capture_output=True, text=True, encoding="utf-8", errors="replace")
        visible = sorted(f for f in more.stdout.split("\0") if f and (self.root / f).is_file()) if more.returncode == 0 else []
        self.untracked_private: List[str] = [f for f in visible if SECRET_FILE_NAMES.search(f)]
        self.untracked: List[str] = [f for f in visible if f not in self.untracked_private and not any(match(f, g) for g in GENERATED_PATTERNS + PRIVATE_DATA_PATTERNS)]
        self.files: List[str] = sorted(self.tracked_set | set(self.untracked))
        self.fileset: Set[str] = set(self.files)
        self.dirs: Set[str] = {str(p).replace("\\", "/") for f in self.files for p in Path(f).parents if str(p) != "."}
        self._text: Dict[str, str] = {}
        self._ignored: Dict[str, bool] = {}

    def text(self, rel: str) -> str:
        if rel not in self._text:
            p = self.root / rel
            try:
                self._text[rel] = p.read_text(encoding="utf-8", errors="replace") if p.stat().st_size <= MAX_TEXT_BYTES else ""
            except OSError:
                self._text[rel] = ""
        return self._text[rel]

    def exists(self, rel: str) -> bool:
        """Tracked, a directory of tracked files, or git-ignored (runtime and build output the checkout is expected to create later).
        Never "happens to exist on this disk": the answer must be the same on a clean CI checkout."""
        rel = rel.rstrip("/")
        if rel in self.tracked_set or rel in self.tracked_dirs:
            return True
        if rel not in self._ignored:
            r = subprocess.run(["git", "-C", str(self.root), "check-ignore", "-q", "--", rel], capture_output=True)
            self._ignored[rel] = r.returncode == 0
        return self._ignored[rel]

    def select(self, *globs: str, suffix: Optional[Iterable[str]] = None) -> List[str]:
        sfx = tuple(suffix) if suffix else None
        return [f for f in self.files if (not globs or any(match(f, g) for g in globs)) and (sfx is None or f.endswith(sfx))]


@functools.lru_cache(maxsize=None)
def _glob_rx(glob: str) -> "re.Pattern[str]":
    return re.compile(re.escape(glob).replace(r"\*\*/", "(?:.*/)?").replace(r"\*\*", ".*").replace(r"\*", "[^/]*").replace(r"\?", "[^/]"))


def match(path: str, glob: str) -> bool:
    """`**` crosses directories, `*` does not."""
    return _glob_rx(glob).fullmatch(path) is not None


# --------------------------------------------------------------------------------------------------------------------------- allowlist
class Allow:
    SECTIONS = ("python_entrypoints", "python_orphans", "python_cycles", "frontend_orphans", "doc_link_exceptions", "retired_identifier_exceptions",
                "dead_branch_exceptions", "boundary_exceptions", "dependency_tooling", "secret_exceptions", "js_cycles", "route_duplicates")

    def __init__(self, path: Path):
        self.path = path
        self.data: Dict[str, list] = {s: [] for s in self.SECTIONS}
        self.used: Set[Tuple[str, int]] = set()
        self.problems: List[str] = []
        if path.exists():
            raw = json.loads(path.read_text(encoding="utf-8"))
            for k, v in raw.items():
                if k.startswith("_"):
                    continue
                if k not in self.SECTIONS:
                    self.problems.append(f"unknown allowlist section {k!r}")
                    continue
                self.data[k] = v
        for sec, items in self.data.items():
            for i, it in enumerate(items):
                if not isinstance(it, dict) or not str(it.get("reason", "")).strip():
                    self.problems.append(f"{sec}[{i}] has no reason: {it!r}")

    def hit(self, section: str, **keys: str) -> bool:
        """True when an entry whose every given key matches (glob for `path`/`file`, equality otherwise) exists; marks it used."""
        for i, it in enumerate(self.data[section]):
            ok = True
            for k, v in keys.items():
                want = it.get(k)
                if want is None:
                    ok = False
                    break
                if k in ("path", "file"):
                    ok = ok and match(v, want)
                else:
                    ok = ok and (want == v)
            if ok:
                self.used.add((section, i))
                return True
        return False

    def stale(self) -> List[str]:
        return [f"{s}[{i}] {it!r}" for s, items in self.data.items() for i, it in enumerate(items) if (s, i) not in self.used]


# --------------------------------------------------------------------------------------------------------------------------- python model
class PyModel:
    """Module table and import graph for backend/torqva, backend/main.py, scripts and tests. Static only."""

    def __init__(self, repo: Repo):
        self.repo = repo
        self.mods: Dict[str, str] = {}          # module name -> repo-relative path (production package only)
        for f in repo.files:
            if f.startswith("backend/torqva/") and f.endswith(".py"):
                name = f[len("backend/"):-3].replace("/", ".")
                if name.endswith(".__init__"):
                    name = name[: -len(".__init__")]
                self.mods[name] = f
        if "backend/main.py" in repo.fileset:
            self.mods["main"] = "backend/main.py"
        self.trees: Dict[str, Optional[ast.AST]] = {}
        self.syntax_errors: List[Tuple[str, int, str]] = []
        for f in repo.files:
            if f.endswith(".py") and not f.startswith("docs/reports/physical_validation/baseline_snapshot"):
                try:
                    self.trees[f] = ast.parse(repo.text(f))
                except SyntaxError as e:
                    self.trees[f] = None
                    self.syntax_errors.append((f, e.lineno or 0, e.msg))

        self._name_of: Dict[str, str] = {p: name for name, p in reversed(self.mods.items())}
        self._imports: Dict[str, list] = {}
        self._nodes: Dict[str, List[ast.AST]] = {}

    def nodes(self, path: str) -> List[ast.AST]:
        """Every node of the file in ast.walk order, walked once for all checks."""
        if path not in self._nodes:
            tree = self.trees.get(path)
            self._nodes[path] = [] if tree is None else list(ast.walk(tree))
        return self._nodes[path]

    def modname_of(self, path: str) -> str:
        return self._name_of.get(path, "")

    def imports(self, path: str, module_level_only: bool = False, with_kind: bool = False):
        """(line, absolute module) for every import in the file; a `from m import n` yields `m` and `m.n`.
        With `with_kind` each item is (line, module, is_from_name): `m.n` of a from-import may be an attribute rather than a module."""
        if path not in self._imports:                              # several checks ask for the same file; its tree is walked once
            self._imports[path] = self._walk_imports(path)
        found = [(ln, m, is_name) for ln, m, is_name, in_func in self._imports[path] if not (module_level_only and in_func)]
        return found if with_kind else [(ln, m) for ln, m, _ in found]

    def _walk_imports(self, path: str) -> list:
        """(line, module, is_from_name, inside a function) for every import of the file."""
        tree = self.trees.get(path)
        if tree is None:
            return []
        modname = self.modname_of(path)
        is_pkg = path.endswith("/__init__.py")
        pkg = modname if is_pkg else modname.rpartition(".")[0]
        out: list = []

        def visit(node: ast.AST, in_func: bool) -> None:
            for ch in ast.iter_child_nodes(node):
                fn = in_func or isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef))
                if isinstance(ch, ast.If) and _is_type_checking(ch.test):
                    for e in ch.orelse:
                        visit_one(e, fn)
                    continue
                visit_one(ch, fn)

        def visit_one(ch: ast.AST, fn: bool) -> None:
            if isinstance(ch, ast.Import):
                out.extend((ch.lineno, a.name, False, fn) for a in ch.names)
            elif isinstance(ch, ast.ImportFrom):
                if ch.level:
                    base = pkg.split(".") if pkg else []
                    base = base[: len(base) - (ch.level - 1)] if ch.level > 1 else base
                    m = ".".join(base + ([ch.module] if ch.module else []))
                else:
                    m = ch.module or ""
                out.append((ch.lineno, m, False, fn))
                out.extend((ch.lineno, f"{m}.{a.name}", True, fn) for a in ch.names)
            visit(ch, fn)

        visit(tree, False)
        return out

    def string_refs(self, path: str) -> Set[str]:
        return {n.value for n in self.nodes(path) if isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value.startswith("torqva.") and " " not in n.value}

    def graph(self, module_level_only: bool = False, strings: bool = True) -> Dict[str, Set[str]]:
        g: Dict[str, Set[str]] = {}
        for name, path in self.mods.items():
            deps = {m for _, m in self.imports(path, module_level_only)} | (self.string_refs(path) if strings else set())
            keep = {d for d in deps if d in self.mods and d != name}
            for d in list(keep):                       # importing a.b.c imports the parent packages first
                parts = d.split(".")
                keep |= {".".join(parts[:k]) for k in range(1, len(parts)) if ".".join(parts[:k]) in self.mods}
            g[name] = keep - {name}
        return g


def _is_type_checking(test: ast.AST) -> bool:
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING")


def sccs(graph: Dict[str, Set[str]]) -> List[List[str]]:
    index, low, on, stack, out, counter = {}, {}, set(), [], [], [0]

    def strong(v: str) -> None:
        index[v] = low[v] = counter[0]
        counter[0] += 1
        stack.append(v)
        on.add(v)
        for w in graph.get(v, ()):
            if w not in index:
                strong(w)
                low[v] = min(low[v], low[w])
            elif w in on:
                low[v] = min(low[v], index[w])
        if low[v] == index[v]:
            comp = []
            while True:
                w = stack.pop()
                on.discard(w)
                comp.append(w)
                if w == v:
                    break
            if len(comp) > 1:
                out.append(sorted(comp))

    sys.setrecursionlimit(10000)
    for v in sorted(graph):
        if v not in index:
            strong(v)
    return out


# --------------------------------------------------------------------------------------------------------------------------- checks
def check_allowlist(ctx) -> List[Finding]:
    return [Finding("allowlist", "error", str(ctx.allow.path.name), 0, p) for p in ctx.allow.problems]


def check_python_imports(ctx) -> List[Finding]:
    fs: List[Finding] = [Finding("python_imports", "error", f, ln, f"syntax error: {msg}") for f, ln, msg in ctx.py.syntax_errors]
    known = set(ctx.py.mods)
    for f, tree in ctx.py.trees.items():
        if tree is None:
            continue
        for ln, m, is_name in ctx.py.imports(f, with_kind=True):
            if not (m == "torqva" or m.startswith("torqva.")):
                continue
            if m in known or any(k.startswith(m + ".") for k in known):
                continue
            if is_name and m.rpartition(".")[0] in known:
                continue                                       # `from torqva.x import name`: a name defined inside an existing module
            fs.append(Finding("python_imports", "error", f, ln, f"import of {m!r} does not resolve to any module in backend/torqva"))
    return fs


def check_python_orphans(ctx) -> List[Finding]:
    g = ctx.py.graph()
    roots = {"main"} | {e["module"] for e in ctx.allow.data["python_entrypoints"]}
    for e in ctx.allow.data["python_entrypoints"]:
        ctx.allow.hit("python_entrypoints", module=e["module"])
    for f in ctx.repo.files:                                    # scripts and docs/eval helpers import production modules
        if f.endswith(".py") and (f.startswith("scripts/") or f.startswith("docs/eval/") or f.startswith("firmware/tools/")):
            for _, m in ctx.py.imports(f):
                if m in ctx.py.mods:
                    roots.add(m)
    seen: Set[str] = set()
    st = [r for r in roots if r in ctx.py.mods]
    while st:
        x = st.pop()
        if x in seen:
            continue
        seen.add(x)
        st.extend(g.get(x, ()))
    test_roots: Set[str] = set()
    for f in ctx.repo.files:
        if f.startswith("backend/tests/") and f.endswith(".py"):
            test_roots |= {m for _, m in ctx.py.imports(f) if m in ctx.py.mods}
    seen_t: Set[str] = set()
    st = list(test_roots)
    while st:
        x = st.pop()
        if x in seen_t:
            continue
        seen_t.add(x)
        st.extend(g.get(x, ()))
    fs: List[Finding] = []
    for m, p in sorted(ctx.py.mods.items()):
        if m in seen or p.endswith("/__init__.py"):
            continue
        if ctx.allow.hit("python_orphans", module=m):
            continue
        if m in seen_t:
            fs.append(Finding("python_orphans", "review", p, 0, f"{m} is reachable only from tests, not from main.py, scripts or a declared entry point"))
        else:
            fs.append(Finding("python_orphans", "error", p, 0, f"{m} is not imported by anything (main.py, scripts, tests); delete it, or declare a `python -m` entry point in the allowlist with a reason"))
    return fs


def check_python_cycles(ctx) -> List[Finding]:
    fs = []
    for comp in sccs(ctx.py.graph(module_level_only=True, strings=False)):
        if ctx.allow.hit("python_cycles", modules=",".join(comp)):
            continue
        fs.append(Finding("python_cycles", "error", ctx.py.mods[comp[0]], 0, "module-level import cycle: " + " -> ".join(comp)))
    return fs


def check_duplicate_routes(ctx) -> List[Finding]:
    methods = {"get", "post", "put", "delete", "patch", "websocket"}
    table: Dict[Tuple[str, str], List[Tuple[str, int, str]]] = collections.defaultdict(list)
    for f in ctx.repo.select("backend/torqva/**", suffix=[".py"]):
        tree = ctx.py.trees.get(f)
        if tree is None:
            continue
        prefixes: Dict[str, str] = {}
        for n in ctx.py.nodes(f):
            if isinstance(n, ast.Assign) and isinstance(n.value, ast.Call) and getattr(n.value.func, "id", getattr(n.value.func, "attr", "")) == "APIRouter":
                pref = ""
                for kw in n.value.keywords:
                    if kw.arg == "prefix" and isinstance(kw.value, ast.Constant):
                        pref = str(kw.value.value)
                for t in n.targets:
                    if isinstance(t, ast.Name):
                        prefixes[t.id] = pref
        for n in ctx.py.nodes(f):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for d in n.decorator_list:
                    if isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute) and d.func.attr in methods and isinstance(d.func.value, ast.Name):
                        if d.args and isinstance(d.args[0], ast.Constant) and isinstance(d.args[0].value, str):
                            table[(d.func.attr.upper(), prefixes.get(d.func.value.id, "") + d.args[0].value)].append((f, n.lineno, n.name))
    fs = []
    for (meth, path), where in sorted(table.items()):
        if len(where) > 1 and not ctx.allow.hit("route_duplicates", route=f"{meth} {path}"):
            fs.append(Finding("duplicate_routes", "error", where[0][0], where[0][1],
                              f"{meth} {path} is registered {len(where)} times: " + ", ".join(f"{w[0]}:{w[1]}" for w in where) + " (the later registration is shadowed)"))
    return fs


def check_retired_identifiers(ctx) -> List[Finding]:
    fs: List[Finding] = []
    exempt = [g for g, _ in EXEMPT_FROM_RETIRED_IDENTIFIERS]
    for f in ctx.repo.files:
        if Path(f).suffix.lower() not in TEXT_SUFFIXES or f.startswith("docs/reports/physical_validation/baseline_snapshot") or any(match(f, g) for g in exempt):
            continue
        t = ctx.repo.text(f)
        if not t:
            continue
        for ident, why in RETIRED_IDENTIFIERS.items():
            if ident not in t:
                continue
            if ctx.allow.hit("retired_identifier_exceptions", file=f, identifier=ident):
                continue
            ln = next((i for i, l in enumerate(t.splitlines(), 1) if ident in l), 0)
            fs.append(Finding("retired_identifiers", "error", f, ln, f"{ident!r}: {why}"))
    return fs


def check_dead_branches(ctx) -> List[Finding]:
    fs: List[Finding] = []
    for f, tree in ctx.py.trees.items():
        if tree is None or f.startswith(("backend/tests/", "docs/")):
            continue
        for n in ctx.py.nodes(f):
            if isinstance(n, (ast.If, ast.While)) and isinstance(n.test, ast.Constant) and not isinstance(n.test.value, str) and not (isinstance(n, ast.While) and n.test.value is True):
                if not ctx.allow.hit("dead_branch_exceptions", file=f):
                    fs.append(Finding("dead_branches", "error", f, n.lineno, f"`{type(n).__name__.lower()} {n.test.value!r}`: the branch is constant, so one side is dead code"))
    rx = re.compile(r"\b(?:if|while)\s*\(\s*(?:true|false|0|1)\s*\)")
    for f in ctx.repo.select("frontend/src/**", suffix=[".js", ".jsx"]):
        if "/tests/" in f:
            continue
        for i, l in enumerate(ctx.repo.text(f).splitlines(), 1):
            if rx.search(l) and not ctx.allow.hit("dead_branch_exceptions", file=f):
                fs.append(Finding("dead_branches", "error", f, i, "constant condition: one side is dead code"))
    return fs


def check_boundaries(ctx) -> List[Finding]:
    fs: List[Finding] = []
    for f in ctx.py.trees:
        for glob, forbidden, why in BOUNDARIES:
            if not match(f, glob):
                continue
            for ln, m in ctx.py.imports(f):
                if (m == forbidden or m.startswith(forbidden + ".")) and not ctx.allow.hit("boundary_exceptions", file=f, module=forbidden):
                    fs.append(Finding("boundaries", "error", f, ln, f"imports {m}: {why}"))
    return fs


JS_IMPORT = re.compile(r"""(?:import|export)\s+(?:[^'"`;]*?\s+from\s+)?['"]([^'"]+)['"]|import\(\s*['"]([^'"]+)['"]\s*\)""")
JS_GLOB = re.compile(r"""import\.meta\.glob\(\s*['"]([^'"]+)['"]""")


def _frontend_graph(repo: Repo):
    src = [f for f in repo.files if f.startswith("frontend/src/")]
    fileset = set(src)
    graph: Dict[str, Set[str]] = {}
    dangling: List[Tuple[str, int, str]] = []
    globs: List[Tuple[str, str]] = []

    def resolve(frm: str, spec: str) -> Optional[str]:
        if not spec.startswith("."):
            return None
        base = os.path.normpath(os.path.join(os.path.dirname(frm), spec.split("?")[0])).replace(os.sep, "/")
        for x in ("", ".js", ".jsx", ".mjs", ".css", ".json", "/index.js", "/index.jsx"):
            if base + x in fileset:
                return base + x
        return ""

    for f in src:
        deps: Set[str] = set()
        if f.endswith((".js", ".jsx", ".mjs")):
            for i, l in enumerate(repo.text(f).splitlines(), 1):
                for m in JS_IMPORT.finditer(l):
                    spec = m.group(1) or m.group(2)
                    r = resolve(f, spec)
                    if r:
                        deps.add(r)
                    elif r == "" and "${" not in spec and not spec.endswith(("/", "*")):
                        dangling.append((f, i, spec))
                for g in JS_GLOB.finditer(l):
                    globs.append((f, g.group(1)))
        elif f.endswith(".css"):
            for m in re.finditer(r"""@import\s+(?:url\()?['"]([^'"]+)['"]""", repo.text(f)):
                r = resolve(f, m.group(1))
                if r:
                    deps.add(r)
        graph[f] = deps
    return src, graph, dangling, globs


def check_frontend(ctx) -> List[Finding]:
    repo = ctx.repo
    if not any(f.startswith("frontend/src/") for f in repo.files):
        return []
    src, graph, dangling, globs = _frontend_graph(repo)
    fs = [Finding("frontend_imports", "error", f, ln, f"relative import {spec!r} does not resolve to a file") for f, ln, spec in dangling]
    html = repo.text("frontend/index.html") if "frontend/index.html" in repo.fileset else ""
    roots = {"frontend/" + m.group(1).lstrip("/") for m in re.finditer(r"""src=["']([^"']+\.m?jsx?)["']""", html)} or {"frontend/src/main.jsx"}
    for f, g in globs:                                          # import.meta.glob pulls in every matching file
        pat = os.path.normpath(os.path.join(os.path.dirname(f), g)).replace(os.sep, "/")
        graph[f] |= {s for s in src if match(s, pat)}
    seen: Set[str] = set()
    st = [r for r in roots if r in graph]
    while st:
        x = st.pop()
        if x in seen:
            continue
        seen.add(x)
        st.extend(graph.get(x, ()))
    test_files = [f for f in src if "/tests/" in f or re.search(r"\.test\.jsx?$", f)]
    seen_t: Set[str] = set()
    st = list(test_files)
    while st:
        x = st.pop()
        if x in seen_t:
            continue
        seen_t.add(x)
        st.extend(graph.get(x, ()))
    for f in sorted(src):
        if f in seen or f in test_files or not f.endswith((".js", ".jsx", ".mjs", ".css")):
            continue
        if ctx.allow.hit("frontend_orphans", file=f):
            continue
        fs.append(Finding("frontend_orphans", "review" if f in seen_t else "error", f, 0,
                          "reachable only from tests" if f in seen_t else "not imported from the application entry point or any test; delete it or allowlist it with a reason"))
    cyc = sccs({k: {d for d in v if d in graph} for k, v in graph.items()})
    for comp in cyc:
        if not ctx.allow.hit("js_cycles", files=",".join(comp)):
            fs.append(Finding("frontend_cycles", "error", comp[0], 0, "import cycle: " + " -> ".join(comp)))
    return fs


LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")
REPO_PATH = re.compile(r"`((?:backend|frontend|firmware|docs|config|scripts|tests)/[A-Za-z0-9_./\-]+\.[A-Za-z0-9]+)`")


def check_docs_links(ctx) -> List[Finding]:
    fs: List[Finding] = []
    for f in ctx.repo.files:
        if not f.endswith(".md") or any(match(f, g) for g in HISTORICAL_DOC_GLOBS) or f.startswith("docs/reports/physical_validation/baseline_snapshot"):
            continue
        base = os.path.dirname(f)
        text = ctx.repo.text(f)
        for i, l in enumerate(text.splitlines(), 1):
            targets: List[Tuple[str, str]] = []
            for m in LINK.finditer(l):
                t = m.group(1).split("#")[0]
                if t and not re.match(r"[a-z][a-z0-9+.\-]*:", t):
                    targets.append(("link", os.path.normpath(os.path.join(base, t)).replace(os.sep, "/") if not t.startswith("/") else t[1:]))
            for m in REPO_PATH.finditer(l):
                if "*" not in m.group(1) and "YYYY" not in m.group(1):
                    targets.append(("path", m.group(1)))
            for kind, tgt in targets:
                if not ctx.repo.exists(tgt) and not ctx.allow.hit("doc_link_exceptions", file=f, target=tgt) and not ctx.allow.hit("doc_link_exceptions", file=f, target="*"):
                    fs.append(Finding("docs_links", "error", f, i, f"{kind} {tgt!r} does not exist"))
    return fs


SOURCE_DOC_PATH = re.compile(r"(?<![A-Za-z0-9_./\-])((?:docs|config)/[A-Za-z0-9_./\-]*[A-Za-z0-9_]\.(?:md|json))\b")
SOURCE_DOC_SUFFIXES = (".py", ".js", ".jsx", ".mjs", ".cpp", ".h", ".hpp", ".c", ".ini", ".yml", ".yaml", ".sh", ".ps1")
SOURCE_DOC_SKIP = ("backend/tests/test_repo_integrity.py", "scripts/check_repo_integrity.py")


def check_source_doc_paths(ctx) -> List[Finding]:
    """A source file or build profile that names a docs/ or config/ file must name one that exists (a moved document leaves stale comments behind)."""
    fs: List[Finding] = []
    for f in ctx.repo.files:
        if not f.endswith(SOURCE_DOC_SUFFIXES) or f in SOURCE_DOC_SKIP or any(match(f, g) for g in HISTORICAL_DOC_GLOBS):
            continue
        for i, l in enumerate(ctx.repo.text(f).splitlines(), 1):
            for m in SOURCE_DOC_PATH.finditer(l):
                tgt = m.group(1)
                if "*" in tgt or "YYYY" in tgt or ctx.repo.exists(tgt) or ctx.allow.hit("doc_link_exceptions", file=f, target=tgt) or ctx.allow.hit("doc_link_exceptions", file=f, target="*"):
                    continue
                fs.append(Finding("source_doc_paths", "error", f, i, f"names {tgt!r}, which does not exist"))
    return fs


def _tooling_allowed(ctx, name: str) -> bool:
    return ctx.allow.hit("dependency_tooling", package=name)


def check_dependencies(ctx) -> List[Finding]:
    fs: List[Finding] = []
    pj = "frontend/package.json"
    if pj in ctx.repo.fileset:
        pkg = json.loads(ctx.repo.text(pj))
        hay = "\n".join(ctx.repo.text(f) for f in ctx.repo.files if f.startswith(("frontend/src/", "frontend/e2e/")) and Path(f).suffix in {".js", ".jsx", ".mjs", ".css", ".html"})
        hay += "\n".join(ctx.repo.text(f) for f in ctx.repo.files if f.startswith("frontend/") and "/" not in f[len("frontend/"):] and Path(f).suffix in {".js", ".mjs", ".html", ".json", ".cjs"} and not f.endswith(("package-lock.json", "package.json")))
        scripts_text = json.dumps(pkg.get("scripts", {}))
        for section in ("dependencies", "devDependencies"):
            for name in sorted(pkg.get(section, {})):
                esc = re.escape(name)
                if re.search(r"""['"]""" + esc + r"""(?:/[^'"]*)?['"]""", hay) or re.search(r"(?<![\w@/.-])" + esc + r"(?![\w-])", scripts_text) or _tooling_allowed(ctx, name):
                    continue
                fs.append(Finding("dependencies", "error", pj, 0, f"{section} entry {name!r} is not referenced by frontend source, tests, config or scripts; remove it or allowlist it with a reason"))
        lock = "frontend/package-lock.json"
        if lock in ctx.repo.fileset:
            top = json.loads(ctx.repo.text(lock)).get("packages", {}).get("", {})
            want = set(pkg.get("dependencies", {})) | set(pkg.get("devDependencies", {}))
            have = set(top.get("dependencies", {})) | set(top.get("devDependencies", {}))
            if want != have:
                fs.append(Finding("dependencies", "error", lock, 0, f"package-lock.json root does not match package.json: {sorted(want ^ have)}"))
    reqs = [r for r in ("backend/requirements.txt", "requirements.txt") + tuple(sorted(f for f in ctx.repo.files if re.fullmatch(r"backend/requirements-[a-z0-9-]+\.txt", f))) if r in ctx.repo.fileset]
    names_of = lambda req: [re.split(r"[<>=!~\[; ]", l.strip(), maxsplit=1)[0] for l in ctx.repo.text(req).splitlines() if l.strip() and not l.startswith(("#", "-"))]
    every_declared = {DIST_IMPORT_NAMES.get(n.lower(), n.lower().replace("-", "_")) for r in reqs for n in names_of(r)}      # backend/requirements-*.txt files extend the main one
    imported = {m.split(".")[0].lower().replace("-", "_") for f in ctx.py.trees for _, m in ctx.py.imports(f)}
    for req in reqs:                                                                  # report-only: import names differ from distribution names
        for n in names_of(req):
            if DIST_IMPORT_NAMES.get(n.lower(), n.lower().replace("-", "_")) not in imported and n.lower() not in LOADED_BY_TOOLING:
                fs.append(Finding("dependencies", "review", req, 0, f"{n!r} is listed but no import of that name was found (the import name may differ from the distribution name)"))
    if reqs:
        local = {"torqva", "main", "conftest"} | {Path(f).stem for f in ctx.py.trees if f.startswith(("backend/tests/", "scripts/", "docs/eval/", "firmware/tools/"))}
        stdlib = set(getattr(sys, "stdlib_module_names", ()))
        seen: Dict[str, str] = {}
        for f in ctx.py.trees:
            if f.startswith(("docs/", "firmware/")):
                continue
            for _, m in ctx.py.imports(f):
                top = m.split(".")[0]
                if top and top not in stdlib and top not in local and top.lower() not in every_declared and top != "__future__":
                    seen.setdefault(top, f)
        for top, f in sorted(seen.items()):
            fs.append(Finding("dependencies", "review", f, 0, f"third-party module {top!r} is imported but not declared in {' or '.join(reqs)}"))
    return fs


def check_secrets(ctx) -> List[Finding]:
    fs: List[Finding] = []
    for f in ctx.repo.untracked_private:                      # name only: the content of an untracked private file is never read
        if not ctx.allow.hit("secret_exceptions", file=f):
            fs.append(Finding("secrets", "error", f, 0, "a credential-style file exists and is not git-ignored, so a commit would include it"))
    for f in ctx.repo.tracked:
        if SECRET_FILE_NAMES.search(f) and not ctx.allow.hit("secret_exceptions", file=f):
            fs.append(Finding("secrets", "error", f, 0, "a credential-style file name is tracked"))
        if Path(f).suffix.lower() not in TEXT_SUFFIXES or f.startswith("docs/reports/physical_validation/baseline_snapshot"):
            continue
        t = ctx.repo.text(f)
        for label, rx in SECRET_PATTERNS:
            for m in rx.finditer(t):
                if not ctx.allow.hit("secret_exceptions", file=f, kind=label):
                    fs.append(Finding("secrets", "error", f, t.count("\n", 0, m.start()) + 1, f"{label} pattern in a tracked file"))
                break
    return fs


def check_generated(ctx) -> List[Finding]:
    return [Finding("generated_files", "error", f, 0, "generated or machine-local file is tracked") for f in ctx.repo.tracked if any(match(f, g) for g in GENERATED_PATTERNS)]


def check_review_candidates(ctx) -> List[Finding]:
    """Heuristic: retired-sounding words in production code, ranked by file. Never fails; a human decides whether each is live behaviour."""
    rx = re.compile(r"(?i:interlock|e-?stop|commissioning|control_blockers|\blegacy\b|\bdeprecated\b)|\bTODO\b|\bFIXME\b|\bHACK\b")      # the markers are upper-case only: 'todo' is also a UI step state
    counts: Dict[str, int] = {}
    for f in ctx.repo.select("backend/torqva/**", "frontend/src/**", "firmware/src/**", "firmware/lib/**"):
        if "/tests/" in f or Path(f).suffix.lower() not in TEXT_SUFFIXES:
            continue
        n = len(rx.findall(ctx.repo.text(f)))
        if n:
            counts[f] = n
    return [Finding("review_candidates", "review", f, 0, f"{n} retired-sounding word(s); confirm each is live behaviour (simulation, wire compatibility, refusal pattern) and not a leftover") for f, n in sorted(counts.items(), key=lambda kv: -kv[1])[:15]]


CHECKS = {
    "allowlist": check_allowlist,
    "python_imports": check_python_imports,
    "python_orphans": check_python_orphans,
    "python_cycles": check_python_cycles,
    "duplicate_routes": check_duplicate_routes,
    "retired_identifiers": check_retired_identifiers,
    "dead_branches": check_dead_branches,
    "boundaries": check_boundaries,
    "frontend": check_frontend,
    "docs_links": check_docs_links,
    "source_doc_paths": check_source_doc_paths,
    "dependencies": check_dependencies,
    "secrets": check_secrets,
    "generated_files": check_generated,
    "review_candidates": check_review_candidates,
}


class Context:
    def __init__(self, repo: Repo, allow: Allow):
        self.repo, self.allow, self.py = repo, allow, PyModel(repo)


def run(root: Path, allowlist: Path, only: Optional[List[str]] = None) -> Tuple[List[Finding], List[str]]:
    repo = Repo(root)
    allow = Allow(allowlist)
    ctx = Context(repo, allow)
    findings: List[Finding] = []
    for name, fn in CHECKS.items():
        if only and name not in only:
            continue
        findings.extend(fn(ctx))
    stale = allow.stale() if not only else []
    return findings, stale


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--root", default=str(HERE.parent), help="checkout to audit (default: this repository)")
    ap.add_argument("--allowlist", default=None, help="allowlist JSON (default: <root>/scripts/integrity_allowlist.json, else the one beside this script)")
    ap.add_argument("--check", action="append", choices=sorted(CHECKS), help="run only this check (repeatable)")
    ap.add_argument("--json", action="store_true", help="print findings as JSON")
    ap.add_argument("--list", action="store_true", help="list the checks and exit")
    args = ap.parse_args(argv)
    if args.list:
        for k, fn in CHECKS.items():
            print(f"{k:20} {(fn.__doc__ or '').strip().splitlines()[0] if fn.__doc__ else ''}")
        return 0
    root = Path(args.root)
    allow_path = Path(args.allowlist) if args.allowlist else (root / "scripts" / "integrity_allowlist.json")
    if not allow_path.exists():
        allow_path = HERE / "integrity_allowlist.json"
    findings, stale = run(root, allow_path, args.check)
    errors = [f for f in findings if f.severity == "error"]
    if args.json:
        print(json.dumps({"errors": [f.as_dict() for f in errors], "review": [f.as_dict() for f in findings if f.severity != "error"], "stale_allowlist": stale}, indent=2))
    else:
        for f in sorted(findings, key=lambda x: (x.severity != "error", x.check, x.path, x.line)):
            print(f)
        for s in stale:
            print(f"[STALE ] allowlist: {s} matches nothing; remove it")
        print(f"\nintegrity: {len(errors)} error(s), {len(findings) - len(errors)} review item(s), {len(stale)} stale allowlist entr{'y' if len(stale) == 1 else 'ies'}")
    return 1 if errors or stale else 0


if __name__ == "__main__":
    sys.exit(main())
