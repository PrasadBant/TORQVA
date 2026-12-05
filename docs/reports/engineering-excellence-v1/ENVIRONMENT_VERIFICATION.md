# Environment verification: what was checked, what is blocked, what the owner must do

Date: 5 December 2026. Branch `cleanup/no-legacy`. Each row says **VERIFIED** (run or read on this machine on this date), **BLOCKED** (cannot be done here, with the reason) or **NOT VERIFIED**. Nothing below changed a file ACL, a service, a package or a Docker image. Dynamic React profiling is deferred to the UI/UX phase, as instructed, and is not covered.

## 1. Windows ACL of secret files (finding S-5 in `CLOSURE_REPORT.md`)

**What the fix does.** `access/file_acl.py` writes a new secret file as an empty file, restricts it to the current user and SYSTEM with `icacls` (inheritance removed), then writes the bytes, and `acl_report` reads the result back. It protects files **written after the change**. A file written earlier keeps whatever ACL it inherited.

**Measured on the owner's existing key store (read only).** `python -m torqva.access.file_acl --check backend\data\device_keys.json` printed `NOT owner-only`. `icacls` on it shows inherited entries (`(I)`) granting **Modify** to three SIDs besides the owner (one of them the local group `CodexSandboxUsers`), Read and Execute to a fourth, and Full to Administrators and SYSTEM; `backend\data` itself carries the same inherited entries. The file is 99 bytes and its contents were **not read**. This is the expected state for a file created before the fix; it is the case the fix does not reach by itself.

**Owner action (not done here, it changes a live file's permissions):** `cd backend; python -m torqva.access.file_acl --fix data\device_keys.json` and the same for the CA, the gateway key, the release-signing key, the saved-network vault key and any `*.pem` you generated before the change, then `--check` each: expect `owner-only`. `--fix` never changes file contents. Do it while the stack is stopped or at least not writing the file.

**What cannot be verified here (BLOCKED).** The check that another Windows account really cannot read a file needs a second standard account, and creating one needs administrator rights, which this session does not have. The existing host tests cover the DACL read-back (SDDL through `icacls /save`, UTF-16-LE), not an access attempt by a different principal. Procedure for the owner, 5 minutes, with an elevated prompt once:
1. `net user torqva-acltest <password> /add` (standard user).
2. As the owner: write a test file with the production helper, `python -c "from torqva.access.file_acl import write_private; write_private(r'C:\temp\acl_probe.bin', b'x')"` (create `C:\temp` first), then `python -m torqva.access.file_acl --check C:\temp\acl_probe.bin` (expect `owner-only`).
3. In another window: `runas /user:torqva-acltest cmd`, then `type C:\temp\acl_probe.bin`. Expected: `Access is denied`. Also run `type backend\data\device_keys.json` as that user **before** `--fix`: it is expected to succeed (that is the current exposure), and to fail after.
4. Remove it: `net user torqva-acltest /delete` and delete the probe file.

## 2. Docker

**State (VERIFIED).** The Docker CLI is installed (client 29.6.1); `docker version` fails with "failed to connect to the docker API at npipe:////./pipe/dockerDesktopLinuxEngine ... The system cannot find the file specified". Docker Desktop is not running and the `com.docker.service` service is Stopped (start type Manual). **BLOCKED**: no image can be built or run.

**What it blocks.** The repository has one Dockerfile, `docker/torqva-pio/Dockerfile` (a PlatformIO 6.1.16 image with the ESP32-S3 platform `espressif32@7.1.3` and the project libraries, for compiling submitted firmware offline with `--network none`). It was **not built** in this or the earlier pass, so its content (pinned platform, offline compile) is **NOT VERIFIED**. Ordinary firmware builds do not need it: `python -m platformio run -e <env>` works on this machine without Docker (all 11 environments compiled in this pass).

**Owner action** to unblock: start Docker Desktop, then `docker build -t torqva-pio docker/torqva-pio` and compile the same environment inside it, compare `firmware.bin` size and SHA-256 with the host build of the same source (a reproducible-build check; they are not guaranteed identical).

## 3. Edge AI toolchain

**Requirements.** `backend/requirements-edge-ai.txt` has **lower bounds only**: torch>=2.7, onnx>=1.20, onnxruntime>=1.20, scipy>=1.14, scikit-learn>=1.6, psutil>=6.1. The floors are the versions the suite was last run with.

| Environment | torch | onnx | onnxruntime | scipy | scikit-learn | numpy | Edge AI tests |
|---|---|---|---|---|---|---|---|
| This machine | 2.7.1+cu118 | 1.20.1 | 1.20.1 | 1.14.1 | 1.6.1 | 2.2.3 | pass in the full suite run |
| Fresh venv (4 Dec 2026), latest resolved | **2.15.0** | **1.23.2** | **1.32.0** | **1.18.1** | **1.9.1** | 2.5.5 | **134 passed, 1 failed** |

**The one failure (VERIFIED as an observation; cause NOT VERIFIED).** `test_the_shipped_model_reproduces_exactly_from_its_recorded_seed_and_data` (`test_torqva_edge_ai_workflow.py`), which retrains `ea-0.1.0` from its recorded seed and data and requires the ONNX file to be byte-identical to the shipped one. In the fresh venv the training ran (seed 7, 70 epochs, as recorded) and `onnx_sha256_equal` was **False**. The only difference between the two runs is the library versions in the table. The most likely reason is that a newer `torch.onnx` exporter or `onnx` serialiser writes different bytes for the same weights; I did not confirm this (for example by comparing the weights, which would show whether training or export differs), and I have not looked at whether the weights are numerically equal. **It is not a defect shown in the shipped model**: the model's own numeric tests passed in both environments. It does mean: a byte-identical reproduction claim holds only on the versions the artifact was built with.

**Owner decision.** Either pin the Edge AI toolchain exactly (`==` for the five libraries, ideally a lock file with hashes) and state that reproduction is exact only there, or change the test to compare the weights, not the serialised bytes, for any other version. Neither was done here: the first is a policy decision (the earlier report already lists "no lock file"), the second changes a test and needs its reason recorded.

**Install procedure that works.** `python -m pip install -r backend/requirements.txt -r backend/requirements-edge-ai.txt` (several GB, PyPI access; this machine has the CUDA 11.8 build of torch, the fresh venv whatever PyPI served for the platform; I did not test a CPU-only wheel on its own). Run the Edge AI tests with the firmware host binaries present: `cd firmware && python -m platformio run -e edge_host` first (the parity tests skip silently without it; use `pytest -rs`).

## 4. Other environment facts

| Item | Result |
|---|---|
| Python | 3.13.12 (system); the fresh venv used the same interpreter |
| PlatformIO | resolves `espressif32@7.1.3`, Arduino-ESP32 2.0.17; `pio test -e native` deletes the `fitl` and `edge_host` binaries, rebuild both before backend tests |
| Fresh install of `backend/requirements.txt` | resolves, `pip check` clean on the fresh venv; this machine's own environment has one local `pip check` conflict (`httpcore`/`h11`), not a repository requirement (`CLOSURE_REPORT.md` section 5) |
| Network | the machine is on a Private-classified Wi-Fi network (`DEPLOYMENT_RUNBOOK.md` section 0 for the exposure this creates) |
| Scratch trees | copies of the tree under the session's temporary folder repeatedly lost files (`__init__.py`, test folders, even `python.exe` in a venv); every run in this pass was therefore made on a tree rebuilt from the real files just before it. A real-tree check shows no file deleted (git reports 0 deletions) |
