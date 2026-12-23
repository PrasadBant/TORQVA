"""Container start-up. With no argument it checks the configuration and becomes the backend; with arguments it runs that command instead, unchecked, so that
`docker compose run --rm torqva python -m torqva.access.auth` can make the first token before any token exists.

The container is for Simulation: it gets no serial device, never auto-connects and never listens for a device link, whatever the environment says.
"""
import json
import os
import sys
import tempfile
from pathlib import Path

GENERATE = "docker compose run --rm torqva python -m torqva.access.auth"
EXIT_CONFIG = 64


def fail(message: str) -> None:
    print(f"TORQVA configuration error: {message}", file=sys.stderr, flush=True)
    raise SystemExit(EXIT_CONFIG)


def read_tokens() -> str:
    """TORQVA_TOKENS, or the content of the file TORQVA_TOKENS_FILE names (a Docker secret). Never printed."""
    value = os.environ.get("TORQVA_TOKENS", "").strip()
    path = os.environ.get("TORQVA_TOKENS_FILE", "").strip()
    if value and path:
        fail("set TORQVA_TOKENS or TORQVA_TOKENS_FILE, not both")
    if path:
        try:
            value = Path(path).read_text(encoding="utf-8-sig").strip()
        except PermissionError:
            fail(f"the token file {path} is not readable by uid {os.getuid()}; a file secret keeps the permissions of the file on the host")
        except (OSError, UnicodeError) as e:
            fail(f"the token file {path} cannot be read ({type(e).__name__})")
    if not value:
        fail("no access token is configured, and there is no default one. Create one with\n"
             f"    {GENERATE}\n"
             'then put its config entry, inside [ ], in TORQVA_TOKENS (for example in a .env file next to compose.yaml):\n'
             '    TORQVA_TOKENS=\'[{"sha256":"<from the command>","user":"<name>","role":"admin"}]\'')
    return value


def check_tokens(raw: str) -> None:
    from torqva.access.auth import TokenAuth
    from torqva.access.hardening import PUBLIC_DEV_TOKEN_SHA256
    try:
        entries = json.loads(raw)
    except ValueError as e:
        fail(f"the token configuration is not valid JSON (line {getattr(e, 'lineno', '?')}, column {getattr(e, 'colno', '?')})")
    if not isinstance(entries, list) or not entries or not all(isinstance(e, dict) for e in entries):
        fail('the token configuration must be a non-empty JSON list of {"sha256", "user", "role"} objects')
    try:
        TokenAuth(entries)
        for e in entries:
            int(e["sha256"], 16)
    except Exception as e:                   # the message of a value error could repeat the value, so only its type is named
        fail(f"a token entry is invalid ({type(e).__name__}): sha256 is 64 hex characters, role is viewer, operator or admin, expires is optional ISO 8601 UTC")
    if any(e["sha256"].lower() == PUBLIC_DEV_TOKEN_SHA256 for e in entries):
        fail("the development token published in the repository is not accepted by a container. Create your own with\n" f"    {GENERATE}")


def check_data_dir(path: str) -> None:
    try:
        Path(path).mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=path):
            pass
    except OSError as e:
        fail(f"the data directory {path} is not writable by uid {os.getuid()} ({type(e).__name__}); use the named volume, or give that uid the folder")


def main(argv: list) -> None:
    if argv:
        os.execvp(argv[0], argv)
    raw = read_tokens()
    check_tokens(raw)
    data = os.environ.get("TORQVA_DATA_DIR") or "/data"
    check_data_dir(data)
    os.environ.update(TORQVA_TOKENS=raw, TORQVA_DATA_DIR=data, TORQVA_AUTOCONNECT="0", TORQVA_DEVICE_LINK="0")
    for name in ("TORQVA_DEVICE_PORT", "TORQVA_ALLOW_PUBLIC_DEV_TOKEN", "TORQVA_TOKENS_FILE"):
        os.environ.pop(name, None)
    # 0.0.0.0 inside the container only; compose publishes it on the host's loopback. --no-proxy-headers: the peer address is never taken from a header.
    # --ws-max-size: the only message a client sends is its token and pings (the same value scripts/development/dev.mjs passes).
    os.execv(sys.executable, [sys.executable, "-m", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers", "--ws-max-size", "65536"])


if __name__ == "__main__":
    main(sys.argv[1:])
