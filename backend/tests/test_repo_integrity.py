"""Tests for scripts/check_repo_integrity.py.

Every rule is exercised twice: a planted violation in a throwaway git repository must be reported, and the clean or allowlisted form must not.
A last test runs the whole check on this repository, so a change that reintroduces a retired identifier, a dangling link, a shadowed route, an
orphan module, an unused dependency or a committed secret fails the normal backend test run as well as CI.
"""
import importlib.util
import inspect
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "check_repo_integrity.py"
spec = importlib.util.spec_from_file_location("check_repo_integrity", SCRIPT)
cri = importlib.util.module_from_spec(spec)
sys.modules["check_repo_integrity"] = cri
spec.loader.exec_module(cri)


@pytest.fixture(autouse=True)
def _throwaway_repositories_use_their_own_index(request, monkeypatch):
    """git obeys these variables over `-C`. When they are inherited (pytest started from a git hook, or with a temporary index), `git add` in a throwaway
    repository replaced the index of the real checkout."""
    if "tmp_path" in inspect.signature(request.function).parameters:
        for k in ("GIT_INDEX_FILE", "GIT_DIR", "GIT_WORK_TREE"):
            monkeypatch.delenv(k, raising=False)


def make_repo(tmp_path, files, allow=None):
    """A throwaway git checkout holding `files` ({relative path: text}). Nothing is committed; `git ls-files` sees the staged files."""
    for rel, text in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "add", "-A"], check=True)
    al = tmp_path.parent / f"{tmp_path.name}-allow.json"      # outside the checkout: an untracked file inside it would be scanned like source
    al.write_text(json.dumps(allow or {}), encoding="utf-8")
    return tmp_path, al


def findings(tmp_path, files, only, allow=None, severity="error"):
    root, al = make_repo(tmp_path, files, allow)
    found, stale = cri.run(root, al, [only])
    return [f for f in found if f.severity == severity], stale


BASE = {"backend/torqva/__init__.py": "", "backend/main.py": "import torqva.a\n", "backend/torqva/a.py": "X = 1\n"}


def msgs(fs):
    return " | ".join(f.message for f in fs)


# ------------------------------------------------------------------------------------------------------------ the repository itself
def test_this_repository_passes_every_integrity_check():
    found, stale = cri.run(ROOT, ROOT / "scripts" / "integrity_allowlist.json")
    errors = [str(f) for f in found if f.severity == "error"]
    assert errors == [] and stale == [], {"errors": errors, "stale_allowlist": stale}


def test_every_allowlist_entry_in_this_repository_has_a_reason():
    raw = json.loads((ROOT / "scripts" / "integrity_allowlist.json").read_text(encoding="utf-8"))
    for section, items in raw.items():
        if section.startswith("_"):
            continue
        for it in items:
            assert str(it.get("reason", "")).strip(), (section, it)


def test_the_command_line_exits_zero_on_a_clean_repository_and_one_on_a_violation(tmp_path):
    clean, al = make_repo(tmp_path / "clean", dict(BASE))
    run = lambda root, a: subprocess.run([sys.executable, str(SCRIPT), "--root", str(root), "--allowlist", str(a), "--check", "python_imports"], capture_output=True, text=True)
    assert run(clean, al).returncode == 0
    dirty, al2 = make_repo(tmp_path / "dirty", {**BASE, "backend/torqva/b.py": "import torqva.missing\n"})
    r = run(dirty, al2)
    assert r.returncode == 1 and "torqva.missing" in r.stdout


def test_json_output_has_errors_review_and_stale_sections(tmp_path):
    root, al = make_repo(tmp_path, {**BASE, "backend/torqva/b.py": "import torqva.missing\n"})
    r = subprocess.run([sys.executable, str(SCRIPT), "--root", str(root), "--allowlist", str(al), "--check", "python_imports", "--json"], capture_output=True, text=True)
    d = json.loads(r.stdout)
    assert set(d) == {"errors", "review", "stale_allowlist"} and d["errors"][0]["check"] == "python_imports"


# ------------------------------------------------------------------------------------------------------------ allowlist discipline
def test_an_allowlist_entry_without_a_reason_is_an_error(tmp_path):
    fs, _ = findings(tmp_path, dict(BASE), "allowlist", {"python_orphans": [{"module": "torqva.a"}]})
    assert fs and "no reason" in fs[0].message


def test_an_unknown_allowlist_section_is_an_error(tmp_path):
    fs, _ = findings(tmp_path, dict(BASE), "allowlist", {"nonsense": []})
    assert fs and "unknown allowlist section" in fs[0].message


def test_an_allowlist_entry_that_matches_nothing_is_reported_as_stale(tmp_path):
    root, al = make_repo(tmp_path, dict(BASE), {"python_orphans": [{"module": "torqva.gone", "reason": "was an entry point"}]})
    found, stale = cri.run(root, al)
    assert stale and "torqva.gone" in stale[0]


# ------------------------------------------------------------------------------------------------------------ python
def test_python_imports_reports_a_module_that_does_not_exist_and_accepts_attributes(tmp_path):
    files = {**BASE, "backend/torqva/b.py": "import torqva.missing\nfrom torqva.a import X\nfrom torqva import a\n"}
    fs, _ = findings(tmp_path, files, "python_imports")
    assert len(fs) == 1 and "torqva.missing" in fs[0].message


def test_python_imports_reports_a_syntax_error(tmp_path):
    fs, _ = findings(tmp_path, {**BASE, "backend/torqva/b.py": "def f(:\n"}, "python_imports")
    assert fs and "syntax error" in fs[0].message


def test_an_unimported_module_is_an_error_and_a_declared_entry_point_is_not(tmp_path):
    files = {**BASE, "backend/torqva/lonely.py": "X = 2\n"}
    fs, _ = findings(tmp_path, files, "python_orphans")
    assert len(fs) == 1 and "torqva.lonely" in fs[0].message
    ok, stale = findings(tmp_path / "ok", files, "python_orphans", {"python_entrypoints": [{"module": "torqva.lonely", "reason": "python -m CLI"}]})
    assert ok == []


def test_a_module_used_only_by_tests_is_a_review_item_not_an_error(tmp_path):
    files = {**BASE, "backend/torqva/helper.py": "X = 3\n", "backend/tests/test_x.py": "import torqva.helper\n"}
    errors, _ = findings(tmp_path, files, "python_orphans")
    review, _ = findings(tmp_path / "r", files, "python_orphans", severity="review")
    assert errors == [] and review and "only from tests" in review[0].message


def test_a_lazy_function_level_import_keeps_a_module_reachable(tmp_path):
    files = {**BASE, "backend/torqva/a.py": "def f():\n    import torqva.lazy\n", "backend/torqva/lazy.py": "X = 1\n"}
    fs, _ = findings(tmp_path, files, "python_orphans")
    assert fs == []


def test_a_module_level_import_cycle_is_an_error_but_a_function_level_one_is_not(tmp_path):
    cyc = {**BASE, "backend/torqva/a.py": "import torqva.b\n", "backend/torqva/b.py": "import torqva.a\n"}
    fs, _ = findings(tmp_path, cyc, "python_cycles")
    assert len(fs) == 1 and "torqva.a" in fs[0].message and "torqva.b" in fs[0].message
    lazy = {**BASE, "backend/torqva/a.py": "import torqva.b\n", "backend/torqva/b.py": "def f():\n    import torqva.a\n"}
    ok, _ = findings(tmp_path / "ok", lazy, "python_cycles")
    assert ok == []


def test_type_checking_imports_do_not_make_a_cycle(tmp_path):
    files = {**BASE, "backend/torqva/a.py": "import torqva.b\n",
             "backend/torqva/b.py": "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    import torqva.a\n"}
    fs, _ = findings(tmp_path, files, "python_cycles")
    assert fs == []


ROUTES = '''from fastapi import APIRouter
r = APIRouter(prefix="/api/torqva")
@r.get("/status")
def one(): return 1
'''


def test_the_same_route_registered_in_two_modules_is_an_error(tmp_path):
    files = {**BASE, "backend/torqva/api/one.py": ROUTES, "backend/torqva/api/two.py": ROUTES.replace("one", "two"), "backend/torqva/api/__init__.py": ""}
    fs, _ = findings(tmp_path, files, "duplicate_routes")
    assert len(fs) == 1 and "GET /api/torqva/status" in fs[0].message and "shadowed" in fs[0].message


def test_different_methods_or_paths_are_not_duplicates(tmp_path):
    other = ROUTES.replace('@r.get("/status")', '@r.post("/status")')
    files = {**BASE, "backend/torqva/api/one.py": ROUTES, "backend/torqva/api/two.py": other.replace("one", "two"), "backend/torqva/api/__init__.py": ""}
    fs, _ = findings(tmp_path, files, "duplicate_routes")
    assert fs == []


def test_a_constant_condition_is_a_dead_branch(tmp_path):
    files = {**BASE, "backend/torqva/b.py": "import torqva.a\nif False:\n    raise ValueError('x')\n"}
    fs, _ = findings(tmp_path, files, "dead_branches")
    assert len(fs) == 1 and fs[0].line == 2


def test_while_true_loops_and_ordinary_conditions_are_not_dead_branches(tmp_path):
    files = {**BASE, "backend/torqva/a.py": "def f(x):\n    while True:\n        if x:\n            break\n"}
    fs, _ = findings(tmp_path, files, "dead_branches")
    assert fs == []


def test_a_constant_condition_in_javascript_is_a_dead_branch(tmp_path):
    files = {**BASE, "frontend/src/main.jsx": "if (false) { run(); }\n"}
    fs, _ = findings(tmp_path, files, "dead_branches")
    assert len(fs) == 1 and fs[0].path == "frontend/src/main.jsx"


@pytest.mark.parametrize("importer,imported", [
    ("backend/torqva/control/manual.py", "torqva.incident_pipeline.supervisor"),
    ("backend/torqva/device/bridge.py", "torqva.simulation.sim"),
    ("backend/torqva/safety/limits.py", "torqva.simulation.sim"),
    ("backend/torqva/intelligence/copilot_x.py", "torqva.control.manual"),
    ("backend/torqva/api/device_routes.py", "torqva.incident_pipeline.supervisor"),
    ("backend/torqva/api/device_routes.py", "torqva.simulation.sim"),
])
def test_architecture_boundaries_forbid_the_listed_imports(tmp_path, importer, imported):
    mods = {"backend/torqva/incident_pipeline/__init__.py": "", "backend/torqva/incident_pipeline/supervisor.py": "",
            "backend/torqva/simulation/__init__.py": "", "backend/torqva/simulation/sim.py": "",
            "backend/torqva/control/__init__.py": "", "backend/torqva/control/manual.py": ""}
    files = {**BASE, **mods, importer: f"import {imported}\n"}
    fs, _ = findings(tmp_path, files, "boundaries")
    assert len(fs) == 1 and imported in fs[0].message


def test_a_boundary_import_inside_a_function_is_still_caught(tmp_path):
    files = {**BASE, "backend/torqva/control/__init__.py": "", "backend/torqva/incident_pipeline/__init__.py": "",
             "backend/torqva/control/manual.py": "def f():\n    from torqva.incident_pipeline import gate\n"}
    fs, _ = findings(tmp_path, files, "boundaries")
    assert len(fs) >= 1


# ------------------------------------------------------------------------------------------------------------ retired identifiers
def test_a_retired_identifier_is_an_error_in_code_and_in_a_current_document(tmp_path):
    files = {**BASE, "backend/torqva/b.py": "import torqva.a\nx = snap['control_blockers']\n", "docs/guide.md": "Use ESTOP_LATCHED.\n"}
    fs, _ = findings(tmp_path, files, "retired_identifiers")
    assert {f.path for f in fs} == {"backend/torqva/b.py", "docs/guide.md"}


def test_retired_variables_and_attribute_names_are_caught_too(tmp_path):
    files = {**BASE, "README.md": "Set TORQVA_DIRECT_MODE and TORQVA_REMOVE_BLOCKERS.\n", "backend/torqva/b.py": "import torqva.a\nx = self.commissioning\ny = physical_control_approved\nz = Mode.HARDWARE\nu = '/device/test/run'\n"}
    fs, _ = findings(tmp_path, files, "retired_identifiers")
    assert {f.message.split("'")[1] for f in fs} == {"TORQVA_DIRECT_MODE", "TORQVA_REMOVE_BLOCKERS", "self.commissioning", "physical_control_approved", "Mode.HARDWARE", "device/test/run"}


def test_history_reports_and_tests_may_name_a_retired_identifier(tmp_path):
    files = {**BASE, "docs/history/old.md": "control_blockers\n", "docs/reports/r.md": "ESTOP_LATCHED\n", "backend/tests/test_x.py": "assert 'control_blockers' not in s\n"}
    fs, _ = findings(tmp_path, files, "retired_identifiers")
    assert fs == []


def test_a_retired_identifier_exception_needs_the_exact_file_and_identifier(tmp_path):
    files = {**BASE, "docs/guide.md": "control_blockers and ESTOP_LATCHED\n"}
    fs, _ = findings(tmp_path, files, "retired_identifiers",
                     {"retired_identifier_exceptions": [{"file": "docs/guide.md", "identifier": "control_blockers", "reason": "explains the removal"}]})
    assert len(fs) == 1 and "ESTOP_LATCHED" in fs[0].message


def test_generic_words_alone_are_not_errors(tmp_path):
    files = {**BASE, "backend/torqva/b.py": "import torqva.a\n# the simulated interlock and e-stop model, and a legacy name\n"}
    fs, _ = findings(tmp_path, files, "retired_identifiers")
    assert fs == []


# ------------------------------------------------------------------------------------------------------------ frontend
FRONT = {"frontend/index.html": '<script type="module" src="/src/main.jsx"></script>', "frontend/src/main.jsx": "import './a.jsx';\n", "frontend/src/a.jsx": "export const A = 1;\n"}


def test_a_relative_import_that_does_not_resolve_is_an_error(tmp_path):
    fs, _ = findings(tmp_path, {**BASE, **FRONT, "frontend/src/a.jsx": "import './gone.jsx';\n"}, "frontend")
    assert len(fs) == 1 and "gone.jsx" in fs[0].message


def test_a_file_nothing_imports_is_an_error_unless_a_test_uses_it(tmp_path):
    files = {**BASE, **FRONT, "frontend/src/dead.jsx": "export const D = 1;\n"}
    fs, _ = findings(tmp_path, files, "frontend")
    assert len(fs) == 1 and fs[0].path == "frontend/src/dead.jsx"
    used = {**files, "frontend/src/tests/dead.test.jsx": "import { D } from '../dead.jsx';\n"}
    errors, _ = findings(tmp_path / "t", used, "frontend")
    review, _ = findings(tmp_path / "t2", used, "frontend", severity="review")
    assert errors == [] and review


def test_a_frontend_import_cycle_is_an_error_and_allowlisting_needs_the_exact_files(tmp_path):
    files = {**BASE, **FRONT, "frontend/src/a.jsx": "import './b.jsx';\n", "frontend/src/b.jsx": "import './a.jsx';\n"}
    fs, _ = findings(tmp_path, files, "frontend")
    assert len(fs) == 1 and fs[0].check == "frontend_cycles"
    ok, _ = findings(tmp_path / "ok", files, "frontend", {"js_cycles": [{"files": "frontend/src/a.jsx,frontend/src/b.jsx", "reason": "pre-existing"}]})
    assert ok == []


def test_dynamic_import_and_import_meta_glob_keep_files_reachable(tmp_path):
    files = {**BASE, **FRONT, "frontend/src/main.jsx": "import './a.jsx';\nconst p = () => import('./lazy.jsx');\nconst g = import.meta.glob('./pages/*.jsx');\n",
             "frontend/src/lazy.jsx": "export default 1;\n", "frontend/src/pages/x.jsx": "export default 2;\n"}
    fs, _ = findings(tmp_path, files, "frontend")
    assert fs == []


# ------------------------------------------------------------------------------------------------------------ docs
def test_a_broken_markdown_link_and_a_missing_repo_path_are_errors(tmp_path):
    files = {**BASE, "README.md": "See [guide](docs/gone.md) and `backend/torqva/nope.py` and [ok](backend/main.py) and [web](https://example.org).\n"}
    fs, _ = findings(tmp_path, files, "docs_links")
    assert len(fs) == 2 and "docs/gone.md" in msgs(fs) and "backend/torqva/nope.py" in msgs(fs)


def test_links_in_history_and_reports_are_not_checked_and_anchors_are_ignored(tmp_path):
    files = {**BASE, "docs/history/old.md": "[x](gone.md)\n", "docs/reports/r.md": "`backend/gone.py`\n", "README.md": "[a](backend/main.py#top)\n"}
    fs, _ = findings(tmp_path, files, "docs_links")
    assert fs == []


def test_a_git_ignored_runtime_path_is_a_valid_reference_but_an_untracked_visible_file_is_not(tmp_path):
    files = {**BASE, ".gitignore": "backend/data/\n", "README.md": "Config lives in `backend/data/device_config.json` and `docs/local-note.md`.\n"}
    root, al = make_repo(tmp_path, files)
    (root / "backend" / "data").mkdir(parents=True, exist_ok=True)
    (root / "backend" / "data" / "device_config.json").write_text("{}", encoding="utf-8")
    (root / "docs").mkdir(exist_ok=True)
    (root / "docs" / "local-note.md").write_text("untracked and not ignored: a clean checkout would not have it", encoding="utf-8")
    found, _ = cri.run(root, al, ["docs_links"])
    assert [f.message for f in found] == ["path 'docs/local-note.md' does not exist"]


def test_a_doc_link_exception_applies_to_one_file_only(tmp_path):
    files = {**BASE, "docs/a.md": "[x](gone.md)\n", "docs/b.md": "[x](gone.md)\n"}
    fs, _ = findings(tmp_path, files, "docs_links", {"doc_link_exceptions": [{"file": "docs/a.md", "target": "*", "reason": "historical"}]})
    assert [f.path for f in fs] == ["docs/b.md"]


# ------------------------------------------------------------------------------------------------------------ dependencies, secrets, generated files
def _pkg(deps, lock_deps=None):
    pkg = {"name": "x", "dependencies": deps, "devDependencies": {}, "scripts": {}}
    lock = {"packages": {"": {"dependencies": lock_deps if lock_deps is not None else deps}}}
    return {"frontend/package.json": json.dumps(pkg), "frontend/package-lock.json": json.dumps(lock)}


def test_an_unreferenced_npm_dependency_is_an_error_and_a_referenced_or_allowlisted_one_is_not(tmp_path):
    files = {**BASE, **_pkg({"react": "1", "left-pad": "1"}), "frontend/src/main.jsx": "import React from 'react';\n"}
    fs, _ = findings(tmp_path, files, "dependencies")
    assert len(fs) == 1 and "left-pad" in fs[0].message
    ok, _ = findings(tmp_path / "ok", files, "dependencies", {"dependency_tooling": [{"package": "left-pad", "reason": "used by the build"}]})
    assert ok == []


def test_a_lockfile_that_disagrees_with_package_json_is_an_error(tmp_path):
    files = {**BASE, **_pkg({"react": "1"}, lock_deps={"react": "1", "extra": "1"}), "frontend/src/main.jsx": "import 'react';\n"}
    fs, _ = findings(tmp_path, files, "dependencies")
    assert len(fs) == 1 and "package-lock.json" in fs[0].message


def test_a_private_key_and_a_credential_file_are_errors(tmp_path):
    header = "-----BEGIN " + "RSA PRIVATE KEY-----"          # assembled here so this file itself does not contain a key header
    files = {**BASE, "scripts/x.py": f"K = '{header}'\n", ".env": "A=1\n"}
    fs, _ = findings(tmp_path, files, "secrets")
    assert {f.path for f in fs} == {"scripts/x.py", ".env"}


def test_an_ordinary_token_name_without_a_secret_value_is_not_flagged(tmp_path):
    files = {**BASE, "scripts/x.py": "TOKEN = os.environ['TORQVA_TOKEN']\nDEV = 'torqva-local-dev-token'\n"}
    fs, _ = findings(tmp_path, files, "secrets")
    assert fs == []


def test_tracked_generated_files_are_errors(tmp_path):
    files = {**BASE, "backend/torqva/__pycache__/a.cpython-313.pyc": "x", "frontend/node_modules/x/index.js": "x"}
    fs, _ = findings(tmp_path, files, "generated_files")
    assert len(fs) == 2


def test_review_candidates_never_produce_errors(tmp_path):
    files = {**BASE, "backend/torqva/b.py": "import torqva.a\n# interlock e-stop legacy TODO\n"}
    errors, _ = findings(tmp_path, files, "review_candidates")
    review, _ = findings(tmp_path / "r", files, "review_candidates", severity="review")
    assert errors == [] and review


# ------------------------------------------------------------------------------------------------------------ the retired-architecture guarantees the rules protect
def test_the_rule_list_names_the_identifiers_the_cleanup_removed():
    for ident in ("control_blockers", "ESTOP_LATCHED", "EMERGENCY_STOP_LATCHED", "TORQVA_ESTOP_INPUT_WIRED", "commands/reset-estop", "_hardware_control_enabled", "isOverrideActive", "torqva.legacy", "E-stop function was tested"):
        assert ident in cri.RETIRED_IDENTIFIERS and cri.RETIRED_IDENTIFIERS[ident].strip()


def test_every_exemption_from_the_retired_identifier_rule_has_a_reason():
    assert cri.EXEMPT_FROM_RETIRED_IDENTIFIERS and all(g and r.strip() for g, r in cri.EXEMPT_FROM_RETIRED_IDENTIFIERS)


# ------------------------------------------------------------------------------------------------------------ untracked files and stale doc paths
def test_a_source_file_that_was_never_added_is_checked_too(tmp_path):
    root, al = make_repo(tmp_path, {**BASE, ".gitignore": "ignored_dir/\n"})
    (root / "backend" / "torqva" / "fresh.py").write_text("import torqva.a\nx = snap['control_blockers']\n", encoding="utf-8")   # untracked, not ignored
    (root / "ignored_dir").mkdir()
    (root / "ignored_dir" / "skipped.py").write_text("x = snap['control_blockers']\n", encoding="utf-8")                         # git-ignored: private or generated
    (root / "backend" / "data").mkdir()
    (root / "backend" / "data" / "recording.py").write_text("x = snap['control_blockers']\n", encoding="utf-8")                  # runtime data is never source
    found, _ = cri.run(root, al, ["retired_identifiers"])
    assert {f.path for f in found} == {"backend/torqva/fresh.py"}


def test_an_untracked_credential_file_is_reported_by_name_only_and_an_ignored_one_is_not(tmp_path):
    root, al = make_repo(tmp_path, {**BASE, ".gitignore": "secrets/\n"})
    (root / ".env").write_text("TOKEN=a-real-looking-value-that-must-never-be-read\n", encoding="utf-8")
    (root / "secrets").mkdir()
    (root / "secrets" / "id_rsa").write_text("x", encoding="utf-8")
    found, _ = cri.run(root, al, ["secrets"])
    assert [(f.path, f.severity) for f in found] == [(".env", "error")]
    assert "a-real-looking-value" not in msgs(found)


def test_a_source_comment_that_names_a_missing_document_is_an_error_and_an_existing_one_is_not(tmp_path):
    files = {**BASE, "docs/guide.md": "# Guide\n", "firmware/platformio.ini": "; see docs/hardware/MISSING_GUIDE.md and docs/guide.md\n",
             "backend/torqva/c.py": "# details: docs/guide.md, config/defaults/absent.json\n"}
    fs, _ = findings(tmp_path, files, "source_doc_paths")
    assert {(f.path, f.message.split(",")[0]) for f in fs} == {("firmware/platformio.ini", "names 'docs/hardware/MISSING_GUIDE.md'"), ("backend/torqva/c.py", "names 'config/defaults/absent.json'")}


def test_a_second_requirements_file_declares_modules_and_a_tool_loaded_requirement_is_not_reported_as_unused(tmp_path):
    files = {**BASE, "backend/torqva/b.py": "import torch\nimport numpy\n", "backend/requirements.txt": "numpy>=1\nuvicorn>=0.2\nghostpkg>=1\n",
             "backend/requirements-edge-ai.txt": "torch>=2\n"}
    fs, _ = findings(tmp_path, files, "dependencies", severity="review")
    assert [f.message for f in fs] == ["'ghostpkg' is listed but no import of that name was found (the import name may differ from the distribution name)"]


def test_a_module_missing_from_every_requirements_file_is_reported_once(tmp_path):
    files = {**BASE, "backend/torqva/b.py": "import torch\n", "backend/requirements.txt": "numpy>=1\n", "backend/requirements-edge-ai.txt": "scipy>=1\n"}
    fs, _ = findings(tmp_path, files, "dependencies", severity="review")
    assert [m for m in (f.message for f in fs) if "'torch'" in m] == ["third-party module 'torch' is imported but not declared in backend/requirements.txt or backend/requirements-edge-ai.txt"]


def test_the_upper_case_todo_marker_is_a_review_candidate_but_a_step_state_named_todo_is_not(tmp_path):
    files = {**BASE, "frontend/src/a.jsx": "const s = { done: 1, todo: 2 };\n", "backend/torqva/c.py": "import torqva.a\n# TODO remove\n"}
    fs, _ = findings(tmp_path, files, "review_candidates", severity="review")
    assert {f.path for f in fs} == {"backend/torqva/c.py"}
