"""The web edge of the backend: which Host names it answers to, the response headers a browser gets, and a record of refused requests.

All three are pure ASGI (no BaseHTTPMiddleware): streamed answers and WebSockets pass through message by message, and nothing here touches the disk on the event loop.

* HostGuard closes DNS rebinding. A page on a name its owner repoints at 127.0.0.1 is same-origin with this API as far as the browser knows, so neither CORS nor
  the WebSocket origin check sees anything foreign. The browser does send that name in Host, so only known names are answered: the loopback names, and whatever
  TORQVA_ALLOWED_HOSTS lists (comma separated names or addresses, no wildcard) for a backend that is meant to be reached by another name.
* RefusalLog notes 401, 403 and 413 answers and server-side WebSocket refusals in security_log, in one place for every router. It never reads a header or a query
  string, so no token can reach the log, and it only watches: a valid request is neither delayed nor refused.
* SecurityHeaders adds the headers a browser enforces, and a Content-Security-Policy to HTML.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
from typing import Any, Awaitable, Callable, Iterable, List, Mapping, Optional, Tuple

from torqva.access import security_log

Scope = dict
Receive = Callable[[], Awaitable[dict]]
Send = Callable[[dict], Awaitable[None]]

LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "::1")
_HOST = re.compile(r"^(?:\[([0-9a-f:.]+)\]|([a-z0-9_.-]+))(?::\d{1,5})?$")


def host_name(value: str) -> Optional[str]:
    """The name of a Host header without port, brackets or trailing dot; None when it is not a well-formed one."""
    m = _HOST.match(value.strip().lower())
    return (m.group(1) or m.group(2).rstrip(".")) if m else None


def allowed_hosts(env: Optional[Mapping[str, str]] = None) -> frozenset:
    env = os.environ if env is None else env
    names = set(LOOPBACK_HOSTS)
    for item in (env.get("TORQVA_ALLOWED_HOSTS") or "").split(","):
        item = item.strip().lower()
        if not item:
            continue
        if item.count(":") > 1 and not item.startswith("["):     # a bare IPv6 address
            item = f"[{item}]"
        name = host_name(item)
        if name is None or "*" in item:
            security_log.note("config_error", "TORQVA_ALLOWED_HOSTS", ignored=item)
            continue
        names.add(name)
    return frozenset(names)


def _peer(scope: Scope) -> str:
    client = scope.get("client")
    return str(client[0]) if client else "?"


class HostGuard:
    def __init__(self, app: Any, hosts: Optional[Iterable[str]] = None) -> None:
        self.app = app
        self.hosts = allowed_hosts() if hosts is None else frozenset(hosts)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        values = [v.decode("latin-1") for k, v in scope["headers"] if k == b"host"]
        if len(values) == 1 and host_name(values[0]) in self.hosts:
            await self.app(scope, receive, send)
            return
        security_log.note("host_refused", _peer(scope), host=values[0] if values else "")
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 4403})
            return
        data = json.dumps({"detail": "host not allowed (set TORQVA_ALLOWED_HOSTS to reach this backend by another name)"}).encode()
        await send({"type": "http.response.start", "status": 421, "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(data)).encode())]})
        await send({"type": "http.response.body", "body": data})


_HTTP_KINDS = {401: "auth_failed", 403: "forbidden", 413: "invalid_request"}
_WS_KINDS = {4400: "ws_refused", 4401: "auth_failed", 4403: "origin_refused", 4408: "ws_refused", 4429: "ws_refused"}


class RefusalLog:
    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        async def watching_send(msg: dict) -> None:
            if msg["type"] == "http.response.start" and msg["status"] in _HTTP_KINDS:
                security_log.note(_HTTP_KINDS[msg["status"]], _peer(scope), method=scope["method"], path=scope["path"], status=msg["status"])
            elif msg["type"] == "websocket.close" and msg.get("code") in _WS_KINDS:
                security_log.note(_WS_KINDS[msg["code"]], _peer(scope), path=scope["path"], code=msg["code"])
            await send(msg)

        await self.app(scope, receive, watching_send)


_INLINE_SCRIPT = re.compile(r"<script(?![^>]*\bsrc\s*=)[^>]*>(.*?)</script>", re.S | re.I)
_DOCS_PATHS = ("/docs", "/redoc", "/docs/oauth2-redirect")


def script_hashes(html: str) -> List[str]:
    """CSP source expressions for the inline scripts of a page. The browser hashes the text after turning CRLF into LF, so this does the same."""
    text = html.replace("\r\n", "\n").replace("\r", "\n")
    return ["'sha256-" + base64.b64encode(hashlib.sha256(body.encode()).digest()).decode() + "'" for body in _INLINE_SCRIPT.findall(text)]


def content_security_policy(index_file: str = "") -> str:
    """Policy for the built app. Read once at start-up: a rebuild that changes the inline theme script needs a restart.
    Styles need 'unsafe-inline' (React style attributes, the editor's injected style elements); scripts do not and do not get it."""
    hashes: List[str] = []
    if index_file and os.path.isfile(index_file):
        with open(index_file, encoding="utf-8") as f:
            hashes = script_hashes(f.read())
    return "; ".join([
        "default-src 'self'",
        " ".join(["script-src 'self'", *hashes]),
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
        "font-src 'self' data: https://fonts.gstatic.com",
        "img-src 'self' data: blob:",
        "connect-src 'self'",
        "worker-src 'self' blob:",
        "object-src 'none'",
        "base-uri 'self'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    ])


_HEADERS: Tuple[Tuple[bytes, bytes], ...] = (
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
    (b"permissions-policy", b"camera=(), microphone=(), geolocation=(), payment=(), usb=(), serial=()"),
    (b"cross-origin-opener-policy", b"same-origin"),
)


class SecurityHeaders:
    """No Strict-Transport-Security: the backend speaks plain HTTP; a TLS front end is the place for it."""

    def __init__(self, app: Any, csp: str = "") -> None:
        self.app = app
        self.csp = (csp or content_security_policy()).encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope["path"]

        async def adding_send(msg: dict) -> None:
            if msg["type"] == "http.response.start":
                headers = list(msg.get("headers") or [])
                present = {k.lower() for k, _ in headers}
                headers += [(k, v) for k, v in _HEADERS if k not in present]
                if path.startswith("/api/torqva/") and b"cache-control" not in present:      # answers with their own rule (ETag revalidation) keep it
                    headers.append((b"cache-control", b"no-store"))
                html = any(k.lower() == b"content-type" and v.startswith(b"text/html") for k, v in headers)
                if html and path not in _DOCS_PATHS and b"content-security-policy" not in present:    # the optional API docs load a CDN
                    headers.append((b"content-security-policy", self.csp))
                msg = {**msg, "headers": headers}
            await send(msg)

        await self.app(scope, receive, adding_send)
