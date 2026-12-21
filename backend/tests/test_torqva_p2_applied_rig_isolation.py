"""Phase 2 applied: the recovery replay rig keeps ground truth out of the engines under test."""
import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RIG = ROOT / "scripts" / "simulation" / "p2_applied_recovery.py"
ENGINES = [ROOT / "backend/torqva/intelligence/recovery.py", ROOT / "backend/torqva/analysis/recovery.py"]
FORBIDDEN = re.compile(r"scenario|ground_truth|truth|\.faults\b|FAULT_KIND_INFO|experiments")


def test_engines_under_test_never_name_ground_truth_or_the_scenario():
    for p in ENGINES:
        hits = [ln for ln in p.read_text(encoding="utf-8").splitlines() if FORBIDDEN.search(ln) and not ln.lstrip().startswith("#")]
        assert not hits, (p.name, hits[:3])


def test_rig_run_episode_never_passes_labels_to_an_engine_call():
    src = RIG.read_text(encoding="utf-8")
    tree = ast.parse(src)
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "run_episode")
    for node in ast.walk(fn):
        if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) and node.value.id == "ep":
            key = node.slice.value if isinstance(node.slice, ast.Constant) else None
            assert key not in ("truth", "class", "family"), key        # labels are read only in score()
    called_with_labels = [n for n in ast.walk(fn) if isinstance(n, ast.Attribute) and n.attr in ("truth",)]
    assert not called_with_labels


def test_truth_is_read_in_score_only():
    tree = ast.parse(RIG.read_text(encoding="utf-8"))
    users = set()
    for fn in (n for n in tree.body if isinstance(n, ast.FunctionDef)):
        for node in ast.walk(fn):
            if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant) and node.slice.value in ("truth", "class"):
                users.add(fn.name)
    assert users <= {"score", "make_manifest"}, users


def test_guarded_role_is_refused_by_the_dev_runner():
    assert 'if a.role != "dev"' in RIG.read_text(encoding="utf-8")
