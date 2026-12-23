# Continuous integration and dependencies

One workflow, `.github/workflows/integrity.yml`, on pushes to `main` and on pull requests. Token permission is `contents: read`, it uses no secret,
actions are pinned to commit SHAs, and nothing is published or deployed.

| Job | What it checks |
|---|---|
| `repo-integrity` | `scripts/check_repo_integrity.py` and its tests |
| `backend-security` | A listed set of access, request-guard, data-platform, recording and manual-control tests against the locked runtime |
| `dependency-audit` | `npm audit --omit=dev`; `pip-audit` on both Python locks |
| `secret-scan` | gitleaks over the whole history, values redacted |
| `container` | compose files parse; the image builds; it refuses to start without a token; a token can be generated without one |
| `frontend` | all Vitest tests and the production build |
| `firmware-native` | PlatformIO host tests |

**Not covered by CI:** the complete backend suite, the Edge AI tests, the firmware-in-the-loop tests, the Windows-only tests (ACLs, sandbox, launcher),
browser tests and anything with hardware. Run `python scripts/development/run_all_checks.py` on a Windows machine before a release.

## Python dependencies

| File | Use |
|---|---|
| `backend/requirements-runtime.txt` | what the backend needs, with minimum versions |
| `backend/requirements.txt` | developers and tests: the runtime file plus the test tools |
| `backend/requirements.lock` | deployments: exact versions with SHA-256 hashes |
| `docker/app/build-requirements.lock` | hashed build tools for the packages published only as source |
| `backend/requirements-edge-ai.txt` | Edge AI training and export, not locked, not in the image |

Regenerate the locks with [uv](https://docs.astral.sh/uv/) after changing a requirement, then run the tests with the locked versions:

```text
uv pip compile --universal --generate-hashes --no-annotate --python-version 3.13 backend/requirements-runtime.txt -o backend/requirements.lock
```

uv keeps the versions already in the output file unless the requirements force a change; add `--upgrade-package <name>` to move one deliberately.
The build tools lock comes from a two-line input, `setuptools>=78.1.1` and `wheel>=0.45`, compiled the same way.
macOS on Intel resolves to an older `esptool` (4.14 allows no current `cryptography` there); that platform is neither tested nor audited.

A lock install, outside Docker:

```text
python -m pip install --require-hashes -r docker/app/build-requirements.lock
python -m pip install --require-hashes --no-build-isolation -r backend/requirements.lock
```

## Known findings (checked 23 Dec 2026)

**Runtime lock:** one finding remains. The package **is** vulnerable; the vulnerable code is not used here.

| | |
|---|---|
| Package | `ecdsa` 0.19.2, installed only because `esptool` 4.14.0 requires it |
| Identifier | PYSEC-2026-1325, CVE-2024-23342, GHSA-wj6h-64fc-37mp (Minerva) |
| Affected | Signing, key generation and ECDH on P-256: timing can reveal the private key. Verification is not affected. The authors plan no fix |
| Use in TORQVA | None. Only the `espsecure` tool of the esptool package imports `ecdsa`; TORQVA calls neither `espsecure` nor `ecdsa`, and neither starting the backend nor importing `esptool` loads it. Firmware is signed and verified with `cryptography` |
| Practical exposure | Someone would have to sign with `espsecure` from this environment while an attacker measures it. Do not sign with `espsecure` here |
| Mitigation | `esptool` 5 no longer requires `ecdsa`. TORQVA uses functions of version 4 for Wi-Fi provisioning and USB flashing that changed in 5, so the change needs a test with a real board |
| Decision | Not replaced now. Move to `esptool` 5 in a phase in which the board may be connected, then remove the CI exception |

**npm runtime packages:** none. **npm development tools:** seven findings remain. All need a major upgrade of vite or vitest, which was not done.
They concern a developer machine while these tools run, not a built or deployed TORQVA.

| Package | Exposure here |
|---|---|
| vite, esbuild | the development server: other web pages could query it, and some file-access bypasses on Windows. It binds to loopback unless a bind address is asked for; do not use a LAN bind on an untrusted network |
| vitest, vite-node | the Vitest UI and API server, which the project's scripts do not start |
| tinypool | needs an attacker who already controls the options of the test runner |
| jsdom, parse5 | parse only the project's own test markup |

**Edge AI toolchain** (developer installs only, not in the runtime lock or the image). Not upgraded, because the numeric parity results were produced
with these versions. No file in `backend/torqva` or `scripts` imports filelock, fsspec, jinja2 or setuptools, and `backend/torqva` calls no `torch.load`.

| Package | What the advisories are about | Exposure here |
|---|---|---|
| filelock (36) | its own lock files: symlinks, permissions and stale-lock handling on a shared machine | used by other libraries only; matters if another local user can write the lock folders |
| onnx (12) | hostile model files (paths to external data, out-of-bounds reads), the model hub, saving external data | TORQVA loads and checks the models it exports or commits; never open a model file from someone else |
| torch (10) | crashes in particular operators, TorchScript, and loading a hostile checkpoint | no checkpoint is loaded; the operators are reached only with TORQVA's own data |
| setuptools (3) | downloading and installing untrusted packages, and file lists when building a source archive | not used at run time; the image build uses a newer, hashed version |
| fsspec (1), jinja2 (1) | a hostile reference file; a hostile template in the sandbox | neither is given outside content |

`torqva/edge_ai/dataset.py` reads its own cache under `.tmp/edge_ai` with `allow_pickle=True`, so whoever can write that folder can run code in the next
training run.

## Base images and actions

Base image digests are in `docker/app/Dockerfile`, action SHAs in the workflow, the gitleaks checksum next to its download. Update them by hand and
review the release notes. No automatic update tool is configured.
