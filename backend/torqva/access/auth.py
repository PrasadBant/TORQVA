"""Bearer-token authentication with roles. FAIL CLOSED: with no tokens configured, every endpoint refuses.

Tokens are never stored in clear: configuration holds SHA-256 digests.
  TORQVA_TOKENS='[{"sha256":"<hex of token>","user":"alice","role":"admin"}]'
Generate a token + digest:  python -m torqva.access.auth
An entry may carry "expires" (ISO 8601 with a UTC offset, such as "2027-01-31T00:00:00Z", or unix seconds): from that moment the token is refused, and an open
WebSocket signed in with it is closed. Without it a token does not expire. An expired token cannot send anything, STOP included, so give it to nobody who must be able to.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from torqva.models.schemas import Role

_ORDER = {Role.VIEWER: 0, Role.OPERATOR: 1, Role.ADMIN: 2}


@dataclass(frozen=True)
class Principal:
    user: str
    role: Role
    expires: Optional[float] = None                   # unix seconds; None never expires

    def expired(self) -> bool:
        return self.expires is not None and time.time() >= self.expires

    def at_least(self, role: Role) -> bool:
        return _ORDER[self.role] >= _ORDER[role]


class AuthConfigError(Exception):
    pass


def parse_expiry(value: Any) -> float:
    """Unix seconds of an "expires" value. Anything unclear is an error: a mistyped expiry must not become a token that never expires."""
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0:
        return float(value)
    if isinstance(value, str):
        try:
            at = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            at = None
        if at is not None and at.utcoffset() == timedelta(0):
            return at.timestamp()
    raise AuthConfigError("expires must be unix seconds or ISO 8601 UTC, for example 2027-01-31T00:00:00Z")


class TokenAuth:
    def __init__(self, entries: Optional[List[Dict[str, str]]] = None):
        self._entries: List[Dict[str, str]] = []
        for e in entries or []:
            if not {"sha256", "user", "role"} <= set(e):
                raise AuthConfigError("token entry needs sha256, user, role")
            Role(e["role"])                              # validates
            if len(e["sha256"]) != 64:
                raise AuthConfigError("sha256 must be 64 hex chars")
            if "expires" in e:
                parse_expiry(e["expires"])
            self._entries.append(dict(e))

    @classmethod
    def from_env(cls) -> "TokenAuth":
        raw = os.environ.get("TORQVA_TOKENS", "")
        return cls(json.loads(raw) if raw else [])

    def entries(self) -> List[Dict[str, str]]:
        return [dict(e) for e in self._entries]

    @property
    def configured(self) -> bool:
        return bool(self._entries)

    def authenticate(self, token: Optional[str]) -> Optional[Principal]:
        if not token or not self._entries:
            return None
        digest = hashlib.sha256(token.encode()).hexdigest()
        found: Optional[Principal] = None
        for e in self._entries:                           # constant-time over all entries
            if hmac.compare_digest(digest, e["sha256"].lower()):
                found = Principal(e["user"], Role(e["role"]), parse_expiry(e["expires"]) if "expires" in e else None)
        return None if found is None or found.expired() else found


def new_token() -> Dict[str, str]:
    t = secrets.token_urlsafe(32)
    return {"token": t, "sha256": hashlib.sha256(t.encode()).hexdigest()}


if __name__ == "__main__":
    n = new_token()
    print("token (give to the user, shown once):", n["token"])
    print("config entry:", json.dumps({"sha256": n["sha256"], "user": "<name>", "role": "operator"}))


def manual_command_denial(action: str, role: Role) -> Optional[str]:
    """Authorize normal motion for operators and admins; STOP is available to all roles."""
    if action != "STOP" and role not in (Role.ADMIN, Role.OPERATOR):
        return "OPERATOR_REQUIRED"
    return None
