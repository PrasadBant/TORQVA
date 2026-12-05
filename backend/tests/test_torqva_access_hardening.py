"""The published development token is refused unless the launcher allows it; download tokens are redacted from access logs."""
import hashlib
import logging
import os
import sys
from pathlib import Path

os.environ.setdefault("PYTEST_CURRENT_TEST", "x")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from torqva.access.auth import TokenAuth  # noqa: E402
from torqva.access.hardening import PUBLIC_DEV_TOKEN_SHA256, RedactQueryToken, redact_query_token, without_public_dev_token  # noqa: E402


def _entry(token, user="u", role="admin"):
    return {"sha256": hashlib.sha256(token.encode()).hexdigest(), "user": user, "role": role}


def test_the_digest_constant_is_the_published_token():
    assert PUBLIC_DEV_TOKEN_SHA256 == hashlib.sha256(b"torqva-local-dev-token").hexdigest()


def test_the_published_token_is_dropped_unless_the_launcher_allows_it():
    a = TokenAuth([_entry("torqva-local-dev-token", "local-dev"), _entry("my-own-secret-token", "alice", "operator")])
    b, n = without_public_dev_token(a, {})
    assert n == 1 and b.authenticate("torqva-local-dev-token") is None and b.authenticate("my-own-secret-token").user == "alice"
    c, n = without_public_dev_token(a, {"TORQVA_ALLOW_PUBLIC_DEV_TOKEN": "1"})
    assert n == 0 and c.authenticate("torqva-local-dev-token").user == "local-dev"
    d, n = without_public_dev_token(a, {"TORQVA_ALLOW_PUBLIC_DEV_TOKEN": "yes"})              # only the exact opt-in value counts
    assert n == 1 and d.authenticate("torqva-local-dev-token") is None


def test_a_backend_whose_only_token_is_the_published_one_fails_closed():
    only = TokenAuth([_entry("torqva-local-dev-token")])
    out, n = without_public_dev_token(only, {})
    assert n == 1 and not out.configured and out.authenticate("torqva-local-dev-token") is None


def test_other_digests_are_untouched_and_case_insensitive():
    up = TokenAuth([{"sha256": PUBLIC_DEV_TOKEN_SHA256.upper(), "user": "x", "role": "admin"}])
    assert without_public_dev_token(up, {})[1] == 1
    assert without_public_dev_token(TokenAuth([_entry("another")]), {})[1] == 0


def test_the_download_token_is_redacted_from_the_access_log():
    assert redact_query_token("/api/torqva/firmware/ota/abc/image?t=0123abcd&x=1") == "/api/torqva/firmware/ota/abc/image?t=[redacted]&x=1"
    assert redact_query_token("/a?x=1&t=secret") == "/a?x=1&t=[redacted]"
    assert redact_query_token("/path?other=t=1") == "/path?other=t=1"
    rec = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d', ("1.2.3.4:5", "GET", "/ota/x/image?t=SECRET", "1.1", 200), None)
    assert RedactQueryToken().filter(rec) is True
    assert "SECRET" not in rec.getMessage() and "[redacted]" in rec.getMessage()
