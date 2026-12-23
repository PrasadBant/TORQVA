"""Hash every file of the owner's REAL runtime stores (backend/data, backend/sessions, backend/torqva/data and ./sessions) before and after a verification run, to prove the run wrote nothing there.

    python scripts/testing/p2c_snapshot_data.py save  <snapshot.json>     # before the run
    python scripts/testing/p2c_snapshot_data.py diff  <snapshot.json>     # after the run: prints added / removed / changed files; exit 1 if any
Reads files only. Never prints file contents. Paths are relative to backend/data; the other folders carry their own prefix.
"""
import hashlib
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "backend" / "data"
OTHER = ("backend/sessions", "backend/torqva/data", "sessions")          # recordings and the recording index live outside backend/data


def _digest(p: Path) -> dict:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return {"sha256": h.hexdigest(), "bytes": p.stat().st_size}


def snap() -> dict:
    """Every file is read and hashed on every call; several at a time, because opening thousands of small files is what takes the time."""
    files = [(p, str(p.relative_to(DATA)).replace("\\", "/")) for p in sorted(DATA.rglob("*"))]
    files += [(p, str(p.relative_to(ROOT)).replace("\\", "/")) for d in OTHER for p in sorted((ROOT / d).rglob("*"))]
    files = [(p, key) for p, key in files if p.is_file()]
    with ThreadPoolExecutor(8) as pool:
        return dict(zip((key for _, key in files), pool.map(_digest, (p for p, _ in files))))


def main() -> int:
    if len(sys.argv) != 3 or sys.argv[1] not in ("save", "diff"):
        print(__doc__)
        return 2
    path = Path(sys.argv[2])
    now = snap()
    if sys.argv[1] == "save":
        path.write_text(json.dumps(now, indent=1), encoding="utf-8")
        print(f"saved {len(now)} files from {DATA} and {', '.join(OTHER)}")
        return 0
    before = json.loads(path.read_text(encoding="utf-8"))
    added = sorted(set(now) - set(before))
    removed = sorted(set(before) - set(now))
    changed = sorted(k for k in set(now) & set(before) if now[k]["sha256"] != before[k]["sha256"])
    for tag, ks in (("ADDED", added), ("REMOVED", removed), ("CHANGED", changed)):
        for k in ks:
            print(f"{tag}: {k}")
    print(f"{len(added)} added, {len(removed)} removed, {len(changed)} changed of {len(before)} files")
    return 1 if (added or removed or changed) else 0


if __name__ == "__main__":
    sys.exit(main())
