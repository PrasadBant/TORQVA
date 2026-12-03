# No-Legacy Development Policy

TORQVA has one architecture at a time. When a design is replaced, the old design is removed in the same change that replaces it. It is not left
behind a flag, a comment, a stub, a renamed file, a second route or a paragraph of documentation. This policy says what that means in practice and
how it is enforced.

The current control architecture is [direct manual control](CONTROL_ARCHITECTURE.md). The interlock, motion-blocker, E-stop-state, commissioning-approval
and ambient-sensor designs that preceded it are retired. Their history is in Git and in `docs/history/` and `docs/reports/`; it is not in the running code.

## 1. What this policy forbids

1. **A second implementation of anything that has one.** One route handler per `(method, path)`, one definition of a constant, one place a limit is enforced.
2. **Stubs and constant branches.** A function whose body is `return True`, a flag that is always false, `if False:`, `if True:`, `if (false)`. Delete the
   function or the branch and keep the live side.
3. **Retired identifiers.** The names listed in `RETIRED_IDENTIFIERS` in `scripts/check_repo_integrity.py` (for example `control_blockers`, `ESTOP_LATCHED`,
   `TORQVA_ESTOP_INPUT_WIRED`, `isOverrideActive`, `torqva.legacy`) must not reappear in code or in current documentation.
4. **Dead code kept "just in case".** Code that nothing imports, exports nothing used, or that only a test of itself exercises. Git is the archive.
5. **Documentation that describes a design that no longer exists.** A document either describes the current system or says in its first lines that it is a
   historical record. Links must resolve.
6. **Names that lie.** A package called `legacy` that is live, an attribute called `commissioning` that holds the operating configuration. Rename it, with
   a pure-move commit, in the change that notices.
7. **Unused dependencies and undeclared ones.** Every entry in `package.json` is used; every third-party import is declared (the second is a review item today
   because the Edge AI toolchain is not yet in `backend/requirements.txt`).

## 2. What is not legacy

Do not delete something because of its name, its age, a lack of text-search hits or a static-analysis report. Each of these is live:

| Looks like legacy | Why it stays |
|---|---|
| `RESET_ESTOP`, `EMERGENCY_STOP`, `blk`, `fm`, `es`, `q` bit 3, positional command numbers | Wire-compatibility with firmware already on a rig. See the [compatibility register](COMPATIBILITY_REGISTER.md). |
| An e-stop or trip latch inside `simulation/` | The simulator models firmware behaviour so simulated incidents are realistic. It never drives hardware. |
| `incident_pipeline/` (gate, Safety Supervisor, dispatcher; and the Diagnostic Workflow) | Gate, supervisor and dispatcher drive the simulated incident loop and have no hardware mode. The workflow serves both modes; its physical side uses the direct-control command path. Each file has live callers (see the register). |
| Copilot regular expressions that mention "interlock" or "e-stop" | They refuse requests to bypass protections. |
| Readers for old recording schemas and old column names | Recordings are evidence; old files must stay readable. |
| `docs/history/`, `docs/reports/`, `docs/eval/`, `docs/reports/physical_validation/baseline_snapshot_*` | Historical research evidence, Copilot retrieval ground truth and recovery baselines. |
| Genuine equipment protections (current, voltage, temperature, overspeed, RPM-loss, heartbeat, authenticated commands, reliable STOP) | They protect the motor and the person at the bench. |

Before removing anything, find its callers with more than a text search: imports, dynamic and string references, routes called by the frontend, wire
names, fixtures and documentation. Print the definition. If the evidence is not conclusive, classify it **UNCERTAIN** and ask the owner.

## 3. Classification vocabulary

Use these words in reviews and in the register: **ACTIVE**, **SHARED**, **OPTIONAL**, **REQUIRED COMPATIBILITY**, **SUPERSEDED**, **DUPLICATE**,
**DEAD**, **ORPHANED**, **GENERATED**, **HISTORICAL**, **UNCERTAIN**. Only SUPERSEDED, DUPLICATE, DEAD and ORPHANED are removed. REQUIRED COMPATIBILITY
needs an entry in the register.

## 4. How a removal is done

1. Name the evidence (call sites searched, route table, reachability, test that exercised it).
2. Remove the code, its tests (only tests that pin the removed behaviour; never weaken a test of behaviour that remains), its documentation and its imports.
3. If a file is deleted or renamed, rebuild the code graph from scratch (see `CLAUDE.md`).
4. Run the integrity check and the affected suites. Record changed or removed assertions and why in the commit message.
5. A rename is its own commit with no other change.

## 5. The checks

`python scripts/check_repo_integrity.py` is static and deterministic. It parses source with `ast` and text rules; it never imports project code, never starts
the backend, never touches `backend/data`, serial ports or the network. It reads the files a commit would contain: tracked files plus files that exist and are not
git-ignored, so a new module that was never `git add`ed is checked too. Private data, credentials, build output and caches are excluded (`.gitignore`, and again by
pattern in the check). A reference *to* a file still needs it tracked, because a clean checkout would not have the untracked one. It fails on:

| Check | Fails when |
|---|---|
| `python_imports` | an import of `torqva.*` resolves to no module, or a file does not parse |
| `python_orphans` | a module is imported by nothing (main, scripts, tests); modules reachable only from tests are review items |
| `python_cycles` | a module-level import cycle exists (function-level and `TYPE_CHECKING` imports are excluded) |
| `duplicate_routes` | one `(method, path)` is registered twice, so the later handler is shadowed |
| `retired_identifiers` | a retired identifier appears outside history, reports and tests |
| `dead_branches` | a Python or JavaScript branch has a constant condition |
| `boundaries` | manual control, the device layer or safety code imports the simulation pipeline or simulator; the Copilot or Edge AI imports command submission |
| `frontend` | a relative import does not resolve, a source file is imported by nothing, or an import cycle exists |
| `docs_links` | a Markdown link or a backticked repo path in a current document does not resolve (tracked, a directory, or git-ignored runtime output) |
| `source_doc_paths` | a source file or build profile names a `docs/` or `config/` file that does not exist (a moved document leaves stale comments behind) |
| `dependencies` | an `npm` dependency is unused, or `package-lock.json` disagrees with `package.json` |
| `secrets` | a private-key block, a well-known token pattern, or a credential-style file name is tracked, or such a file exists and is not git-ignored (reported by name; an untracked file is never read) |
| `generated_files` | `node_modules`, `__pycache__`, build output or `graphify-out` is tracked |

`review_candidates` and the Python dependency report are heuristics. They list candidates and never fail the run.

Run it before you push: `python scripts/check_repo_integrity.py` (add `--check NAME`, `--json`, or `--root PATH` to audit another checkout).
`backend/tests/test_repo_integrity.py` tests every rule with a planted violation and runs the whole check on this repository, so the normal backend
test run enforces it too. `.github/workflows/integrity.yml` runs the check, the frontend suite and build, and the firmware host tests on every pull request.

### Exceptions

`scripts/integrity_allowlist.json` holds the exceptions. Every entry needs a written `reason`. An entry that matches nothing is reported as stale and
fails the run. Add an entry only after confirming the finding is intentional; the preferred fix is to change the code or the document. Do not widen a
pattern to make a check pass.

## 6. Branch protection (recommended; not applied)

This change did not modify any remote repository setting. For the default branch we recommend requiring a pull request, requiring the three
`integrity` workflow jobs (`repo-integrity`, `frontend`, `firmware-native`) to pass, requiring branches to be up to date, and disallowing force-pushes
and deletion. The remote CI workflow has not been run by this change; it is verified only by running the same commands locally.

## 7. Hardware and release rules that outlive any cleanup

- No agent or script opens a serial port, operates a motor, flashes firmware or performs an OTA deployment without the owner's explicit instruction.
- Firmware is compiled and tested natively in development. Any edit under `firmware/src`, `firmware/lib/torqva_core` or `firmware/platformio.ini`
  changes the `TORQVA_SRC_HASH` fingerprint, so the binary on a rig no longer matches the source; say so in the change.
- Do not change motor calibration, controller gains, pin mappings or physical operating limits as part of a cleanup.
- Do not fabricate measurements or scientific results, and do not delete research evidence, model artifacts or recovery backups.
