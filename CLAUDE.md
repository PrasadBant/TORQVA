@AGENTS.md

# graphify

A code knowledge graph of this repo lives in `graphify-out/` (`GRAPH_REPORT.md` and `graph.json`). It covers **code files only** (AST extraction, no LLM). Docs and images are not in it.

## Rules

1. **Read the graph before opening source.** For a codebase question, read the relevant parts of `graphify-out/GRAPH_REPORT.md` first, then run targeted queries:
   - `graphify explain "Name"` for one node and its neighbours
   - `graphify path "A" "B"` for a chain between two concepts
   - `graphify query "question" --budget 1500` for broad context
2. **Never load `graphify-out/graph.json` whole.** It is about 11.6 MB. Query it through the CLI.
3. **Verify before relying on it.** Name matching is fuzzy and name-based `calls` edges are INFERRED. Known problems:
   - `get()` is three unrelated functions (`backend/torqva/incident_pipeline/workflow.py`, `frontend/src/pages/simulation/evaluation.jsx`, `scripts/development/copilot_model_bench.py`). Its edge count is not a real hub.
   - `explain "DeviceBridge"` first matched a docstring rationale node in a test file. The class is `backend/torqva/device/serial_bridge.py:95`.
   - A path through `._reconnect()` resolved to `provisioning.py`, not the bridge.
   Open the source file at the cited location before making a claim or an edit.
4. **After code changes**, run `graphify update .` from the repo root. It re-extracts code (about 10 s) and merges additions and edits.
5. **After deleting or renaming a code file**, `update` does not remove the old nodes. Do a clean rebuild: move `graphify-out/graph.json` aside, run `graphify update .`, then save the manifest (see below). Delete the moved file afterwards.
6. **Save the manifest** after any rebuild, so `--update` can detect changes:
   ```
   python -c "from pathlib import Path; from graphify.detect import detect, save_manifest; save_manifest(detect(Path('.'))['files'])"
   ```
7. **Encoding:** run with `PYTHONUTF8=1` (set at user level on this machine). Without it, the report write fails on Windows with a cp1252 error.
8. **Sensitive files** are excluded by `.gitignore`, `.graphifyignore`, and graphify's built-in secret detection. Do not add exclusions that would hide source, and do not add secrets to the graph.
9. **Do not run semantic extraction** (`/graphify` on docs or images) without asking first. It costs many tokens.
10. **No git hooks** are installed. Do not commit `graphify-out/`; it is in `.gitignore`.
