"""Loads a Copilot gold set with its version-aware successors applied.

The frozen files (gold_dev.json, gold_heldout.json) are read as they are. For an item named in docs/eval/copilot/gold_successors.json whose expected answer is the
firmware version in the source tree, the successor's `must` and `truth_re` are derived from the CURRENT value of TORQVA_FW_VERSION and replace the stored ones for
the evaluation only. A successor with derive=static carries its own `must`, `truth` and `truth_re` (a documented fact that was corrected against the source,
with the evidence in its `reason`). The original is kept on the item as `superseded` so a report can show both.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

REPO = Path(__file__).resolve().parents[2]
GOLD_DIR = REPO / "docs" / "eval" / "copilot"
VERSION_RE = re.compile(r'#define\s+TORQVA_FW_VERSION\s+"([^"]+)"')


def source_fw_version(repo: Path = REPO) -> Optional[str]:
    p = repo / "firmware" / "src" / "drivers" / "config_pins.h"
    m = VERSION_RE.search(p.read_text(encoding="utf-8", errors="replace")) if p.exists() else None
    return m.group(1) if m else None


def raw(name: str) -> Dict[str, Any]:
    """The stored file exactly as frozen."""
    return json.loads((GOLD_DIR / f"gold_{name}.json").read_text(encoding="utf-8"))


def successors(name: str) -> Dict[str, Dict[str, Any]]:
    p = GOLD_DIR / "gold_successors.json"
    if not p.exists():
        return {}
    return {s["id"]: s for s in json.loads(p.read_text(encoding="utf-8"))["successors"] if s.get("set") == name}


def evaluation_version(name: str) -> Dict[str, Any]:
    """The evaluation version the current successors define for a set (gold_successors.json `evaluation_versions`, the last entry). A result scored under
    one version is not comparable with a result under an earlier version whose entry says comparable_to_previous = false."""
    p = GOLD_DIR / "gold_successors.json"
    versions = json.loads(p.read_text(encoding="utf-8")).get("evaluation_versions", {}).get(name, []) if p.exists() else []
    return dict(versions[-1]) if versions else {"version": f"{name}-v1", "successors": []}


def effective_items(name: str, repo: Path = REPO) -> List[Dict[str, Any]]:
    """The items to evaluate: stored items, with each successor's derived expectation applied."""
    items = [dict(i) for i in raw(name)["items"]]
    succ = successors(name)
    ver = source_fw_version(repo)
    for it in items:
        s = succ.get(it["id"])
        if not s:
            continue
        if s.get("derive") == "static":
            it["superseded"] = {"must": it["must"], "truth": it.get("truth"), "truth_re": it["truth_re"], "reason": s.get("reason", "")}
            it["must"], it["truth"], it["truth_re"] = list(s["must"]), s["truth"], s["truth_re"]
            it["gold_era"] = s.get("valid_from", "")
            continue
        if s.get("derive") != "source_fw_version" or not ver:
            continue                                            # nothing derivable: the stored expectation stays and the validity check reports it
        it["superseded"] = {"must": it["must"], "truth_re": it["truth_re"], "reason": s.get("reason", "")}
        it["must"] = [re.escape(ver)]
        it["truth_re"] = r'TORQVA_FW_VERSION\s+"' + re.escape(ver) + '"'
        it["gold_era"] = ver
    return items
