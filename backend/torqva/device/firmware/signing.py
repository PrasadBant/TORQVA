"""Release signing for images this backend built itself, on the host and never inside a build.

``signing_status`` reports WHY an image can or cannot be signed (the earlier signer swallowed every error and answered "" which the page could only show as "no
signature supplied"). The private key path and passphrase come only from the backend's own environment (``TORQVA_OTA_SIGNING_KEY``, and
``TORQVA_OTA_SIGNING_PASSPHRASE`` or ``TORQVA_OTA_SIGNING_PASSPHRASE_FILE``); they are never logged, returned by an API, or handed to a build process (see
``builder.build_environment``). A key whose public half is not the backend's trusted release key is refused: the device would reject its signatures anyway.
"""
from __future__ import annotations

import base64
import hashlib
import os
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from .firmware import canonical

KEY_ENV = "TORQVA_OTA_SIGNING_KEY"
PASS_ENV = "TORQVA_OTA_SIGNING_PASSPHRASE"
PASS_FILE_ENV = "TORQVA_OTA_SIGNING_PASSPHRASE_FILE"
SECRET_ENV_NAMES = {KEY_ENV, PASS_ENV, PASS_FILE_ENV}

# States, in the order the page words them.
NOT_CONFIGURED, KEY_MISSING, PASSPHRASE_REQUIRED, WRONG_PASSPHRASE, KEY_MISMATCH, READY, UNUSABLE = (
    "NOT_CONFIGURED", "KEY_MISSING", "PASSPHRASE_REQUIRED", "WRONG_PASSPHRASE", "KEY_MISMATCH", "READY", "KEY_UNUSABLE")

_ADVICE = {
    NOT_CONFIGURED: "Set TORQVA_OTA_SIGNING_KEY to the release signing key file in the environment the backend starts in. Images built here are then signed automatically.",
    KEY_MISSING: "The file named by TORQVA_OTA_SIGNING_KEY does not exist.",
    PASSPHRASE_REQUIRED: "The signing key is passphrase-encrypted. Set TORQVA_OTA_SIGNING_PASSPHRASE (or TORQVA_OTA_SIGNING_PASSPHRASE_FILE) in the backend's environment; the page never asks for it.",
    WRONG_PASSPHRASE: "The passphrase does not open the signing key.",
    KEY_MISMATCH: "The signing key is not the pair of the trusted release key (TORQVA_OTA_PUBLIC_KEY): the device would reject its signatures.",
    UNUSABLE: "The signing key could not be loaded.",
    READY: "Images built here are signed automatically on the backend host, outside the build.",
}


def _passphrase(env: Dict[str, str]) -> Optional[bytes]:
    pw = env.get(PASS_ENV)
    if pw:
        return pw.encode("utf-8")
    pf = env.get(PASS_FILE_ENV)
    if pf:
        try:
            return Path(pf).read_text(encoding="utf-8").rstrip("\r\n").encode("utf-8")
        except OSError:
            return None
    return None


def _load(env: Dict[str, str]) -> Tuple[str, Any, str]:
    """(state, key or None, detail). Never raises, never includes key material in the detail."""
    path = (env.get(KEY_ENV) or "").strip()
    if not path:
        return NOT_CONFIGURED, None, _ADVICE[NOT_CONFIGURED]
    p = Path(path)
    if not p.is_file():
        return KEY_MISSING, None, _ADVICE[KEY_MISSING]
    try:
        raw = p.read_bytes()
    except OSError as e:
        return UNUSABLE, None, f"{_ADVICE[UNUSABLE]} ({type(e).__name__})"
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        encrypted = b"ENCRYPTED" in raw[:160]              # "BEGIN ENCRYPTED PRIVATE KEY" (PKCS#8) or a "Proc-Type: 4,ENCRYPTED" header (legacy)
        pw = _passphrase(env)
        if encrypted and pw is None:
            return PASSPHRASE_REQUIRED, None, _ADVICE[PASSPHRASE_REQUIRED]
        try:
            key = serialization.load_pem_private_key(raw, password=pw if encrypted else None)
        except (ValueError, TypeError) as e:
            return (WRONG_PASSPHRASE, None, _ADVICE[WRONG_PASSPHRASE]) if encrypted else (UNUSABLE, None, f"{_ADVICE[UNUSABLE]} ({type(e).__name__})")
        if not isinstance(key, ec.EllipticCurvePrivateKey) or key.curve.name != "secp256r1":
            return UNUSABLE, None, f"{_ADVICE[UNUSABLE]} It is not an ECDSA P-256 key."
        return READY, key, _ADVICE[READY]
    except Exception as e:                                                      # noqa: BLE001 - reported as a state, not raised
        return UNUSABLE, None, f"{_ADVICE[UNUSABLE]} ({type(e).__name__})"


def _fingerprint_of_public(pub: Any) -> str:
    from cryptography.hazmat.primitives import serialization
    der = pub.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return hashlib.sha256(der).hexdigest()[:16]


def signing_status(trusted_fingerprint: str = "", env: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """What the page shows: a state, an actionable sentence, and the public fingerprint (never any secret)."""
    env = dict(os.environ) if env is None else env
    state, key, detail = _load(env)
    fp = ""
    if key is not None:
        fp = _fingerprint_of_public(key.public_key())
        if trusted_fingerprint and fp != trusted_fingerprint:
            state, detail = KEY_MISMATCH, _ADVICE[KEY_MISMATCH]
    return {"state": state, "ready": state == READY, "detail": detail, "key_fingerprint": fp or None, "trusted_fingerprint": trusted_fingerprint or None}


def sign_image(version: str, data: bytes, trusted_fingerprint: str = "", env: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """Sign the image with the host key. ``signature`` is "" unless the state is READY; the state and detail say why."""
    env = dict(os.environ) if env is None else env
    state, key, detail = _load(env)
    if key is None:
        return {"state": state, "signature": "", "detail": detail}
    fp = _fingerprint_of_public(key.public_key())
    if trusted_fingerprint and fp != trusted_fingerprint:
        return {"state": KEY_MISMATCH, "signature": "", "detail": _ADVICE[KEY_MISMATCH]}
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    msg = canonical(version, len(data), hashlib.sha256(data).hexdigest())
    sig = base64.b64encode(key.sign(msg.encode("utf-8"), ec.ECDSA(hashes.SHA256()))).decode("ascii")
    return {"state": READY, "signature": sig, "detail": f"signed with key {fp}"}
