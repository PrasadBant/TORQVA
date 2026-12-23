"""Start-up hardening of the API's credentials and logs.

* The development token in this repository's launcher is public. The backend refuses it unless the launcher that started it says every listener is loopback-only
  (TORQVA_ALLOW_PUBLIC_DEV_TOKEN=1), so a backend started any other way (uvicorn by hand, a service, a LAN launcher) cannot be signed in to with a published value.
* One-time download tokens travel in a query string (``?t=``). The access log must not keep them.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
from typing import Mapping, Optional, Tuple

from torqva.access.auth import TokenAuth

PUBLIC_DEV_TOKEN_SHA256 = hashlib.sha256(b"torqva-local-dev-token").hexdigest()


def without_public_dev_token(auth: TokenAuth, env: Optional[Mapping[str, str]] = None) -> Tuple[TokenAuth, int]:
    """Returns (auth without the published development token unless explicitly allowed, number of entries removed)."""
    env = os.environ if env is None else env
    if env.get("TORQVA_ALLOW_PUBLIC_DEV_TOKEN") == "1":
        return auth, 0
    entries = auth.entries()
    kept = [e for e in entries if e["sha256"].lower() != PUBLIC_DEV_TOKEN_SHA256]
    if len(kept) == len(entries):
        return auth, 0
    return TokenAuth(kept), len(entries) - len(kept)


_ABSOLUTE_PATH = re.compile(r"""(?:[A-Za-z]:[\\/]|\\\\|(?<![\w.])/(?=[\w.~-]+/))[^'"\n:*?<>|]*""")


def without_paths(text: object) -> str:
    """Exception text that goes into a response: an OSError names the file it failed on, and that is this computer's business."""
    return _ABSOLUTE_PATH.sub("<path>", str(text))


def spreadsheet_safe(cell: object) -> object:
    """A CSV cell that a spreadsheet shows instead of running: text that starts like a formula gets a leading apostrophe. Numbers, also as text, stay what they are."""
    if not isinstance(cell, str) or not cell.startswith(("=", "+", "-", "@", "\t", "\r")):
        return cell
    try:
        float(cell)
    except ValueError:
        return "'" + cell
    return cell


_TOKEN_QUERY = re.compile(r"([?&]t=)[^&\s\"']+")


def redact_query_token(text: str) -> str:
    return _TOKEN_QUERY.sub(r"\1[redacted]", text)


class RedactQueryToken(logging.Filter):
    """uvicorn's access record carries the request target as its third argument; the download token in it is replaced before any handler formats the line."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3 and isinstance(args[2], str):
            record.args = args[:2] + (redact_query_token(args[2]),) + args[3:]
        elif isinstance(record.msg, str):
            record.msg = redact_query_token(record.msg)
        return True


def install_access_log_redaction() -> None:
    lg = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, RedactQueryToken) for f in lg.filters):
        lg.addFilter(RedactQueryToken())
