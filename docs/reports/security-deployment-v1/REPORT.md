# Phase 7: security hardening and deployment engineering

Date: 23 December 2026. Base commit: `2aeb58a`. State: **development-complete.** The closure of the same day corrected the key permissions, checked access from another computer and corrected
documents; it is included below.

This is an engineering report. It is not a security certification, not a physical safety certification and not a claim of production readiness. No serial port was
opened, no motor command reached a board, nothing was flashed and no firmware file was changed. What was not checked says NOT VERIFIED.

## 1. Result in short

- **Changed for users:** opened directly, the backend answers only on this computer's own names until others are listed (section 3).
- 1 high-severity access flaw, 3 high-severity resource or disclosure flaws in imports and SQL, and 1 high-severity data-integrity flaw were confirmed, fixed and tested.
- Twelve key files from earlier work that another local group could read are now restricted to the owner. Replacing the keys is still recommended and is the owner's decision (section 6).
- The current firmware source evaluates no protective trip. Several documents said the opposite and were corrected. The deficiency itself is unchanged (section 9).
- TORQVA can now be installed from a hashed lock or started with Docker Compose for Simulation.

## 2. Confirmed vulnerabilities and corrections

Rows 1 to 7 and 9 were reproduced on the old code. Rows 8, 10, 11 and 12 were confirmed by reading the code, and in part by reproduction. Tests cover the corrected behaviour of every row except the
message-size limit and the development server's address, which are start settings. Most of the new tests use new modules, so running them on the old code only fails at import and proves nothing more.

| # | Severity | Finding and impact | Root cause | Correction |
|---|---|---|---|---|
| 1 | High | **DNS rebinding.** A web page on a foreign name that resolves to this computer could call the API as administrator with the published development token | No check of the `Host` header | `access/web_guard.py`: only loopback and `TORQVA_ALLOWED_HOSTS` are answered (421; WebSocket 4403) |
| 2 | High | **Memory exhaustion by SQL.** One analyst query could take all memory of the backend, which also carries STOP | DuckDB's memory limit does not cover every function | Queries run in a separate process with a 1 GB limit set by the operating system, below-normal priority, no TORQVA settings in its environment, stopped at the deadline (`warehouse/query_worker.py`) |
| 3 | High | **SQL showed server paths and settings** through `json_serialize_plan` | Function missing from the block list | Blocked, with the related functions |
| 4 | High | **ZIP import could exhaust memory** when an entry lies about its size (over 900 MB read) | The declared size was trusted | Reads are bounded by what really arrives |
| 5 | High (data) | **Damaged raw warehouse rows could be hidden.** Reprocessing reported success on a damaged file; forgetting or merging copied the rows into a file with a new, valid checksum | Rewrites did not check the recorded checksum | Reprocess, forget, merge and dataset export refuse a damaged file and `verify` keeps naming it (`warehouse/store.py`) |
| 6 | Medium | An instance with its own data folder still listed the real recordings, and had no write guard | One path did not follow `TORQVA_DATA_DIR`; the guard ran only under tests | Path fixed; the guard arms itself in any such process |
| 7 | Medium | SQL could spill 20 GB to disk, and a cancelled query could keep running | Limits too wide | Spill limit 2 GB, process ended at the deadline |
| 8 | Medium | `provision_ota.py` wrote an image that contains the Wi-Fi password with inherited permissions | No owner-only write | Written owner-only |
| 9 | Medium | Killing the launcher left backend and web server running when started from a Windows virtual environment | The guard watched the starter program of the environment | Watches the real launcher (`process_guard.py`) |
| 10 | Low | Text cells that start like a formula were executed by spreadsheets after an import or export | No neutralisation | One shared rule for recordings, hardware logs and recovery exports |
| 11 | Low | Raw device log lines showed message authentication codes to viewers | Redaction applied to one export only | Applied to both log routes |
| 12 | Low | No security headers or content policy; API documentation public; exception text with paths; unlimited WebSocket connections and message size; no record of refused sign-ins; web development server on all interfaces | Never set | Set, bounded or off by default. Documentation needs `TORQVA_API_DOCS=1` |

Checked and found in order: every API route refuses a missing or wrong token; no cookies, so no cross-site request forgery path; no unsafe HTML in the web app; the
content policy gives no violation on the pages checked in headless Chrome.

## 3. Direct manual control

START, STOP, speed, PWM and ramp semantics, operator permissions and STOP priority are unchanged. No interlock, trip, approval or limit was added.

**What did change is which addresses reach the backend directly** (the correction of finding 1). Opened at this computer's network address on port 8000, the backend refuses every request with 421,
**STOP included**, until that address is listed in `TORQVA_ALLOWED_HOSTS`. Through the development web server on port 5173, pages and commands work from a network address when that server is started
for the network, and only the live connection needs the address in `TORQVA_CORS_ORIGINS`. The exact steps are in
[configuration](../../deployment/CONFIGURATION.md#using-torqva-from-another-computer).

| Checked with a simulated board and with the real servers, using the headers another computer sends | Result |
|---|---|
| This computer | Works as before |
| A listed address: sign-in, START, STOP, live connection | Works; the same command lines reach the simulated board as from this computer |
| A listed address without a token, or as viewer sending START | 401, 403 |
| An address or name that is not listed, directly | 421; live connection refused; nothing reaches the board |
| A foreign name through the web server | 403 |

A second physical computer and its firewall were NOT VERIFIED. In `manual.py` and `serial_bridge.py` only comments changed.

Software timing over HTTP on 127.0.0.1 with an in-memory transport, identical exports of the base commit and of the final code, milliseconds. Not a physical latency.

| Case | Base (2 runs) | New (3 runs) |
|---|---|---|
| STOP, median | 0.97 to 1.05 | 0.95 to 1.13 |
| STOP, slowest of 400 | 1.6 to 2.4 | 1.9 to 4.4 |
| START, median | 1.88 to 1.90 | 1.88 to 2.04 |
| STOP while four clients send wrong tokens, median | 5.89 to 5.91 | 6.33 to 6.51 |
| The same, slowest of 1,500 | 33 to 41 | 18 to 43 |

An earlier build of this phase had one pause of 73 to 93 ms per run in the last case. It was one full garbage collection over all objects loaded at start. These are now set aside after start
(`gc.freeze` in `backend/main.py`), and the pause is gone. The median under a flood is about 0.5 ms higher. The probable cause is the record made of each refusal; this was not isolated.
`measure_stop_contention.py` runs again; no motion line followed a STOP.

## 4. Dependencies

| Set | Before | After |
|---|---|---|
| Python runtime | Known vulnerabilities in starlette 1.0.0, anyio 4.8.0, idna 3.10, certifi 2024.12.14, pygments 2.19.1, ecdsa 0.19.2 | Fixed in the hashed `backend/requirements.lock`, except **ecdsa 0.19.2**: no fixed release exists. It comes with esptool and signs nothing here |
| Web app, shipped packages | 0 | 0 |
| Web app, development tools | 8 (3 critical, 2 high, 3 moderate) | 7: `semver` fixed. The others need new major versions of vite and vitest; they are not in the shipped files |
| Edge AI training extras | Findings in torch, onnx and helper packages | Unchanged; not part of the installation or the container |

New application packages: **none**. New files that pin what was already used: `requirements-runtime.txt`, `requirements.lock`, `docker/app/build-requirements.lock`. Tools used only in CI: pip-audit, gitleaks. Test tool now named in
`requirements.txt`: psutil (it measures the backend's memory while a query asks for gigabytes).

**The system-wide Python of the development computer still has the old versions.** It was not changed, because other programs use it. The checked way to update is a new virtual environment from the lock:
[installation](../../deployment/INSTALLATION.md).

## 5. Secret scan

gitleaks 8.30.1 ran locally over the whole history, and separately over the 78 changed and new files of this phase, with values hidden. The new files gave no finding. In the history there were
six: test fixtures, constants or the published development token. **No real secret was found.** With
`.gitleaks.toml`, which names those six, the result is clean. The tool counted 239 of 240 non-merge commits; the reason for the difference is not known. History was not rewritten.

Privacy, not secrets: 29 tracked files contain local user paths and some contain addresses from the bench network. They were already public. Nothing was changed.

## 6. Credential permissions

With the owner's authorisation the permissions of **12 files** were corrected on 23 December 2026 with `restrict_to_owner`: two firmware signing keys, one Wi-Fi provisioning image, four bench certificate
keys and five backup copies of the device key file.

| Check, on all 12 | Result |
|---|---|
| Accounts with access | The owner and SYSTEM only; nothing inherited; no entry for administrators |
| Effective rights of the extra group and of its two members, asked from Windows | None. A public certificate that was left alone still shows read access, so the check can tell the difference |
| Owner can read | Yes |
| SHA-256 and size compared with before | Identical, so the backup manifests stay valid |
| Device keys used by the running backend | Were already owner-only; not touched |

The rights were computed by Windows from the access lists; a sign-in as one of those accounts was not tried. An administrator can still take ownership. The key folder still lets the group read **new**
files copied into it by hand; files the application writes are owner-only.

**Still to do by the owner:** the keys were readable for some time. That is a risk, not proof of misuse. Replacing them is recommended, first the release signing key the board trusts. Nothing was deleted,
revoked or replaced. Steps, and which of them need the board on USB: [credentials and rotation](../../security/CREDENTIALS_AND_ROTATION.md).

A key of a developer tool, not of TORQVA, was printed by a process listing into a local session transcript. It is in no file or commit of this repository. The owner was told to replace it, and
`AGENTS.md` now forbids printing command lines or environments unfiltered.

File permission behaviour on POSIX was tested inside the Linux container, not inferred from Windows: the `p7` tests and `test_torqva_file_acl.py` gave 126 passed and 11 skipped (Windows-only
cases). These runs used a copy made before the last edits (the check for damaged warehouse files and the garbage-collection change); the container smoke test used the final code. macOS is NOT VERIFIED.

## 7. Production data isolation

Checksums of all real data (3,458 files, 714 MB: stores, recordings, index) were taken three times on 23 December 2026: before the work, directly before the complete regression, and after it.
**All three are identical**: nothing added, removed or changed. The running application was stopped for the last two.

**A fourth comparison at the closure** showed the same 3,458 files, none added or removed, and three changed: `action_recommendations.json`, `diagnostic_investigations.json` and
`recovery_verifications.json`. They were written within one second, five seconds after the application had been restarted on the real data. The application reassesses the last state when it starts. On copies
of two older data folders the previous release and the new code both rewrote the first two files at start, and no others; the rewrite of the third was not reproduced. All 1,301 recording files are identical.
There is no saved calibration file; the device settings and all other stores are identical. Nothing was changed back.

**Three files more than in Phase 6** (3,455): `sim_model_cache/live_fit_*.bin` (two) and `research_set_*.bin` (one). The application wrote these caches of fitted simulation models on 23 December at
19:25, before the first Phase 7 checksum. They hold no measured data and are built again when missing.

- The 20 contaminated Physical models- The seven recordings with mixed provenance are unchanged, and the audit still classifies all seven as contaminated and excluded.
- The production warehouse was not created. No real data was migrated.

## 8. Docker, native installation, CI and release

**Container** (`compose.yaml`, `docker/app/`): Simulation and analysis only. It runs as user 10001 with a read-only file system, no Linux capabilities, no device, no Docker socket, and a port on
127.0.0.1 only. It refuses to start without a token, with malformed tokens or with the published development token. The final image was built from the final code and checked:

| Check | Result |
|---|---|
| Start on an empty volume, until healthy | 5.8 s; restart 3.4 s |
| 401 without or with a wrong token, 421 for a foreign host, foreign WebSocket origin refused, web app served | Passed |
| Simulated START, SET_SPEED, STOP; device STOP without a device | Accepted; rejected as "DEVICE NOT CONNECTED" |
| Stop during an open recording | 1.1 s, recording complete |
| Backup, and restore into a new volume | Recordings complete, new recording possible |
| Two heavy SQL queries at once | Refused at the memory limit; health stayed 200; container not killed |
| Secrets, recordings or tests in the layers (12,628 entries) | None |
| Size | 702 MB unpacked |

The first build took about 5 minutes on this computer, a rebuild after a code change 8 s.

**Native**: a new virtual environment from the hashed lock, `npm ci` and the production build, start, sign-in, simulation and shutdown were checked on Windows. The environment took about 2 minutes.
Start (9.7 s), sign-in, simulated START, SET_SPEED and STOP, and shutdown were repeated in that environment with the final code.

**CI** (`.github/workflows/integrity.yml`): read-only permission, actions pinned to commits that were compared with their release tags, no secrets, nothing published. Jobs: integrity, backend
security tests, dependency audit, secret scan of the history, container build, web app tests and build, firmware host tests. The workflow file passes actionlint. In its first run on GitHub
(commit `36c2db9`) six of seven jobs passed. The backend job had 301 passed, 34 skipped and one failure: `test_audit_log_is_append_only` needed audit entries that other tests had written, and had none when
it ran on its own worker. The audit log itself was in order. The test now writes its own entry. That run also skipped six SQL memory tests because `psutil` was missing; it is now a test requirement.
The result of later runs is shown on GitHub.

**Release**: `scripts/release/build_release.py` writes version information, a CycloneDX bill of materials, checksums and a source archive. It was tried on a clean clone. The archive is 408 MB because
evidence images are tracked. No release or tag was made.

## 9. Remaining vulnerabilities and limits

| Item | Severity | State |
|---|---|---|
| Keys that were readable until 23 December have not been replaced | Medium | Owner decision, section 6 |
| The firmware source evaluates no current, voltage, temperature, overspeed, RPM-loss or heartbeat trip, and accepts motion commands without a session | High, physical | Known; firmware was out of scope. Do not rely on TORQVA to protect the rig or a person |
| Comments in firmware files still describe removed protections | Documentation | Listed in [operating limits](../../architecture/OPERATING_LIMITS.md) for the next firmware review; no firmware file was changed. `AGENTS.md` is corrected |
| `ecdsa` 0.19.2 is vulnerable (CVE-2024-23342) | Low here | The vulnerable signing code is never loaded. [Assessment](../../deployment/CI_CD.md) |
| The audit log and command records are in memory and end with the process | Medium | Open. A disk write in front of STOP would be the wrong fix |
| Two long queries can hold both query places for 20 seconds each | Low | Accepted; others get 429 |
| `edge_ai/dataset.py` loads its own local cache file in a format that can run code | Low | Open. Only someone who can already write to that folder could use it; found late, not changed |
| STOP from another computer is refused on port 8000 until the address is listed | Operational | Intended, see section 3. List the address and test STOP before use |
| No request throttling | Low | Accepted: tokens are 256-bit random values |
| An expired token cannot send STOP | Operational | Documented; tokens expire only when an entry says so |
| Plain HTTP from the backend | Medium outside this computer | Loopback by default; use TLS in front for anything else |
| No Secure Boot or flash encryption on the board | Physical | Unchanged |

NOT VERIFIED: a search of all responses for planted secrets, directory junctions inside a recordings folder, native installation on Linux or macOS, and every physical behaviour including
STOP latency on the rig.

## 10. Backup and recovery

Checked on isolated copies: an interrupted recording, a cut-off line, a recording changed after closing, lost and damaged warehouse files in each layer, a damaged catalogue, older data opened
by the new version, and a rollback to an earlier release. The 3,454 files in the existing backup manifests match (the device key file is not in them). No backup was changed or deleted.
Procedure: [backup and recovery](../../deployment/BACKUP_AND_RECOVERY.md).

Folders outside the repository that could be removed, **not deleted**: working copies of Phases 2, 3, 5 and 6 (about 5.7 GB). The Phase 5 folder holds a device key copy and must be
treated as secret.

## 11. Complete regression

Run once on 23 December 2026, before the closure, with the patched packages, inside the operating-system sandbox.

| Check | Result |
|---|---|
| Backend | 3,227 collected, 3,227 accounted for: **3,225 passed, 0 failed, 2 skipped** (both test POSIX permission bits). 6 min 33 s with 4 workers |
| Web app | **1,063 passed** in 89 files |
| Production build | Passed |
| Repository integrity | 0 errors, 17 items to review (as a check on an index that includes the new files; until they are committed, a plain run reports links to untracked files) |
| Production build in headless Chrome, isolated backend | All 17 pages and their tabs opened: no content-policy violation, no console error, no server error. Code editor, 3D pin view, Digital Twin, charts, CSV export and report window work. An injected inline script was blocked |
| Container | Section 8 |
| Closure: focused tests after the last corrections (tests and documents only) | 127 passed, 1 skipped (POSIX permission bits): access control, host names, live connection, file permissions, exports, STOP priority, direct operator commands |

The first attempt was stopped by the system because memory was low: the web app tests alone need up to 3.3 GB. The regression was then run in two parts, one after the other; together they
cover every check. Firmware host tests were not repeated because no firmware file changed. No endurance test was run.

## 12. Acceptance criteria

| # | Criterion | State |
|---|---|---|
| 1 | Existing security architecture audited | Met |
| 2 | Confirmed serious application vulnerabilities corrected or reported as blockers | Met |
| 3 | Authentication and authorization verified | Met |
| 4 | Credential storage appropriately protected | Met since the closure, section 6; replacement of the keys remains recommended |
| 5 | SQL and file access restrictions verified | Met; directory junctions inside a recordings folder NOT VERIFIED |
| 6 | Production-data isolation strengthened and verified within documented boundaries | Met |
| 7 | Existing control semantics unchanged | Met for commands, permissions and STOP priority. Which addresses reach the backend did change, see section 3 |
| 8 | Deployment reproducible in tested environments | Met on Windows and with Docker on Windows; other systems NOT VERIFIED |
| 9 | CI/CD and release procedures documented and verified where possible | Met; the CI workflow runs on GitHub, section 8 |
| 10 | Required regression tests pass | Met |
| 11 | Production data unchanged | Met |
| 12 | Quarantines and provenance restrictions intact | Met |
| 13 | No secret values in Git history or public reports | Met for what gitleaks detects |
| 14 | Known limitations documented | Met, section 9 |

**Readiness:** suitable for one computer or a trusted local network, for Simulation and analysis. Not verified for operating the physical rig, and not meant for exposure to the internet.

## 13. Files

Changed (48):

```text
.github/workflows/integrity.yml
AGENTS.md
README.md
backend/main.py
backend/requirements.txt
backend/tests/conftest.py
backend/tests/test_torqva_api.py
backend/tests/test_torqva_p6_warehouse_access.py
backend/torqva/access/auth.py
backend/torqva/access/hardening.py
backend/torqva/api/device_routes.py
backend/torqva/api/diagnostics_routes.py
backend/torqva/api/edge_ai_routes.py
backend/torqva/api/recording_routes.py
backend/torqva/api/routes.py
backend/torqva/api/simulation_routes.py
backend/torqva/api/warehouse_routes.py
backend/torqva/control/manual.py
backend/torqva/device/firmware/studio.py
backend/torqva/device/hardware_diag.py
backend/torqva/device/serial_bridge.py
backend/torqva/intelligence/recovery.py
backend/torqva/storage_paths.py
backend/torqva/telemetry/recording.py
backend/torqva/telemetry/recording_workspace.py
backend/torqva/warehouse/__init__.py
backend/torqva/warehouse/analytics.py
backend/torqva/warehouse/datasets.py
backend/torqva/warehouse/pipeline.py
backend/torqva/warehouse/platform.py
backend/torqva/warehouse/store.py
backend/torqva/write_guard.py
docs/README.md
docs/architecture/API_REFERENCE.md
docs/architecture/CONTROL_ARCHITECTURE.md
docs/architecture/DATA_PLATFORM.md
docs/architecture/OPERATING_LIMITS.md
docs/architecture/PROJECT_OVERVIEW.md
docs/architecture/REPOSITORY_STRUCTURE.md
docs/architecture/TORQVA_ARCHITECTURE.md
docs/architecture/software.md
docs/reports/SECURITY_AUDIT.md
frontend/package-lock.json
frontend/vite.config.js
scripts/development/dev.mjs
scripts/development/measure_stop_contention.py
scripts/development/process_guard.py
scripts/setup/provision_ota.py
```

New (34):

```text
.dockerignore
.gitleaks.toml
CHANGELOG.md
backend/requirements-runtime.txt
backend/requirements.lock
backend/tests/test_torqva_p7_data_files.py
backend/tests/test_torqva_p7_data_sql.py
backend/tests/test_torqva_p7_data_storage.py
backend/tests/test_torqva_p7_exports.py
backend/tests/test_torqva_p7_recovery_data.py
backend/tests/test_torqva_p7_recovery_stop_script.py
backend/tests/test_torqva_p7_security_log.py
backend/tests/test_torqva_p7_web_edge.py
backend/tests/test_torqva_p7_web_routes.py
backend/torqva/access/security_log.py
backend/torqva/access/web_guard.py
backend/torqva/warehouse/query_worker.py
compose.yaml
docker/app/Dockerfile
docker/app/build-requirements.lock
docker/app/compose.token-file.yaml
docker/app/entrypoint.py
docker/app/healthcheck.py
docs/deployment/BACKUP_AND_RECOVERY.md
docs/deployment/CI_CD.md
docs/deployment/CONFIGURATION.md
docs/deployment/DOCKER.md
docs/deployment/INSTALLATION.md
docs/deployment/RELEASE_PROCESS.md
docs/reports/security-deployment-v1/REPORT.md
docs/security/CREDENTIALS_AND_ROTATION.md
docs/security/SECURITY_ARCHITECTURE.md
docs/security/THREAT_MODEL.md
scripts/release/build_release.py
```
