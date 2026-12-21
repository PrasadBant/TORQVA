"""Phase 2 applied: the Page 6 criteria variant is off by default, and only the benchmark rig turns it on."""
import re
from pathlib import Path

from torqva.intelligence.recovery import RecoveryVerificationEngine

ROOT = Path(__file__).resolve().parents[2]


def test_default_variant_is_shipped(tmp_path):
    eng = RecoveryVerificationEngine(diag=None, store_path=tmp_path / "r.json")
    assert eng.criteria_variant == "shipped"


def test_nothing_in_the_product_selects_the_v2_variant():
    hits = []
    for p in (ROOT / "backend" / "torqva").rglob("*.py"):
        for ln in p.read_text(encoding="utf-8").splitlines():
            if re.search(r"criteria_variant\s*=\s*[\"']v2", ln):
                hits.append(p.name)
    assert not hits, hits


def test_v2_branches_are_guarded_by_the_variant():
    src = (ROOT / "backend/torqva/intelligence/recovery.py").read_text(encoding="utf-8")
    assert src.count('getattr(self, "criteria_variant", "shipped") == "v2"') == 2
