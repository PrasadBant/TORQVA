"""Request guard: authenticate before reading a body, and bound how much of it is read.

FastAPI parses a request body (JSON, or a multipart upload spooled to disk) BEFORE it runs the authentication dependency of the route, so without this layer an
anonymous client could make the backend buffer or store an arbitrarily large body just to be told 401. This pure ASGI middleware, placed inside CORS so its answers
still carry the CORS headers the browser needs:

* for a request that can carry a body (POST, PUT, PATCH, DELETE) under /api/torqva/ (where every authenticated route lives; a path elsewhere still gets the router's own 404), refuses a missing or unknown bearer token with the same 401/503 answer as the route's own
  dependency, before any of the body is read. The role of the token is still decided by the route (403 stays the route's answer);
* refuses a body larger than the limit of its route, from the declared Content-Length when there is one and by counting the bytes actually received when there is not
  (chunked uploads), with 413. The limits sit a little above the application's own caps, so a legitimate file near its cap still reaches the application and gets its
  own, more specific, message:
    firmware image upload        the inactive OTA partition size (TORQVA_OTA_MAX_BYTES, default 3264 KiB) plus 1 MiB of form overhead
    dataset / session import     MAX_IMPORT_ZIP_BYTES (25 MiB) plus 1 MiB
    firmware source files        16 MiB (200 files of up to 512 KiB each, as JSON)
    configuration restores       4 MiB
    every other request          2 MiB

GET, HEAD and OPTIONS, WebSocket scopes and everything outside /api/torqva/ pass through untouched (the one-time-token firmware download routes and the health check are GETs).
"""
from __future__ import annotations

import json
import os
import re
from typing import Any, Awaitable, Callable, List, Optional, Pattern, Tuple

from torqva.access.auth import TokenAuth

MiB = 1024 * 1024
DEFAULT_LIMIT = 2 * MiB
_BODY_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def default_rules() -> List[Tuple[Pattern[str], int]]:
    try:
        ota = int(os.environ.get("TORQVA_OTA_MAX_BYTES") or 3264 * 1024)
    except ValueError:
        ota = 3264 * 1024
    return [
        (re.compile(r"^/api/torqva/firmware/releases$"), ota + MiB),
        (re.compile(r"^/api/torqva/recording/import$"), 25 * MiB + MiB),
        (re.compile(r"^/api/torqva/firmware/studio/[^/]+/files$"), 16 * MiB),
        (re.compile(r"^/api/torqva/(firmware|hardware)/restore$"), 4 * MiB),
    ]


class _TooLarge(BaseException):
    """Aborts the read. A BaseException on purpose: FastAPI turns any Exception raised while it parses a body into a generic 400."""


class RequestGuard:
    def __init__(self, app: Any, auth: TokenAuth, rules: Optional[List[Tuple[Pattern[str], int]]] = None, default_limit: int = DEFAULT_LIMIT) -> None:
        self.app, self.auth = app, auth
        self.rules = default_rules() if rules is None else rules
        self.default_limit = default_limit

    def limit_for(self, path: str) -> int:
        for rx, n in self.rules:
            if rx.match(path):
                return n
        return self.default_limit

    async def __call__(self, scope: dict, receive: Callable[[], Awaitable[dict]], send: Callable[[dict], Awaitable[None]]) -> None:
        if scope["type"] != "http" or scope["method"] not in _BODY_METHODS or not scope["path"].startswith("/api/torqva/"):
            await self.app(scope, receive, send)
            return
        headers = {k: v for k, v in scope["headers"]}
        # 1. authentication before any body is read (same answers as routes.principal)
        if not self.auth.configured:
            await self._reply(send, 503, {"detail": "authentication is not configured; TORQVA API is disabled"})
            return
        raw = headers.get(b"authorization", b"").decode("latin-1")
        token = raw[7:].strip() if raw.lower().startswith("bearer ") else None
        if self.auth.authenticate(token) is None:
            await self._reply(send, 401, {"detail": "invalid or missing bearer token"}, [(b"www-authenticate", b"Bearer")])
            return
        # 2. size
        limit = self.limit_for(scope["path"])
        declared = headers.get(b"content-length")
        if declared is not None:
            try:
                n = int(declared)
            except ValueError:
                await self._reply(send, 400, {"detail": "invalid Content-Length"})
                return
            if n < 0:
                await self._reply(send, 400, {"detail": "invalid Content-Length"})
                return
            if n > limit:
                await self._too_large(send, limit)
                return
        received = 0
        started = False

        async def counting_receive() -> dict:
            nonlocal received
            msg = await receive()
            if msg["type"] == "http.request":
                received += len(msg.get("body", b""))
                if received > limit:
                    raise _TooLarge()
            return msg

        async def tracking_send(msg: dict) -> None:
            nonlocal started
            if msg["type"] == "http.response.start":
                started = True
            await send(msg)

        try:
            await self.app(scope, counting_receive, tracking_send)
        except _TooLarge:
            if not started:
                await self._too_large(send, limit)

    async def _too_large(self, send: Callable[[dict], Awaitable[None]], limit: int) -> None:
        await self._reply(send, 413, {"detail": {"code": "TOO_LARGE", "message": f"the request body is larger than the {limit} bytes this route accepts"}},
                          [(b"connection", b"close")])

    @staticmethod
    async def _reply(send: Callable[[dict], Awaitable[None]], status: int, body: dict, extra: Optional[List[Tuple[bytes, bytes]]] = None) -> None:
        data = json.dumps(body, separators=(",", ":")).encode()
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(data)).encode()), *(extra or [])]})
        await send({"type": "http.response.body", "body": data})
