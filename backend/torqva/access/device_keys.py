"""Per-device authentication keys for the authenticated USB session (see firmware/lib/torqva_core/communication/auth.h).

The key file lives outside the repository's tracked content (backend/data/device_keys.json, git-ignored) and is never logged, returned by an API, or put in a snapshot.
Provisioning is a deliberate offline step (scripts/setup/provision_device_key.py): generate 32 random bytes, store them here, write them into the device's NVS.
A device whose id is empty or the factory default has no key: an unprovisioned identity cannot be authenticated.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import tempfile
import threading
from pathlib import Path
from typing import Dict, Optional

from torqva.intelligence.snapshots import keep_original, read_text_patiently
from torqva.access.file_acl import write_private

_ID = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
FACTORY_IDS = ("", "UNPROVISIONED")


class KeyStoreError(ValueError):
    pass


class KeyStore:
    def __init__(self, path: Optional[str] = None):
        self._path = Path(path) if path else None
        self._lock = threading.Lock()
        self._keys: Dict[str, str] = {}
        self.load_error: Optional[str] = None
        self._load()

    def _load(self) -> None:
        if not self._path or not self._path.exists():
            return
        try:
            d = json.loads(read_text_patiently(self._path))
            self._keys = {k: v for k, v in d.get("keys", {}).items() if _ID.match(k) and k not in FACTORY_IDS and isinstance(v, str) and _HEX64.match(v)}
        except Exception as e:                                                  # noqa: BLE001
            self.load_error = f"device key file ignored: {type(e).__name__}"    # a damaged file yields NO keys, never a guessed one
            self._keys = {}

    def get(self, device_id: Optional[str]) -> Optional[bytes]:
        with self._lock:
            h = self._keys.get(device_id or "")
            return bytes.fromhex(h) if h else None

    def provision(self, device_id: str, rotate: bool = False) -> bytes:
        """Creates and stores a new random 32-byte key. Refuses factory ids and an existing key unless rotate=True. Returns the key ONCE, for writing into the device."""
        if not _ID.match(device_id or "") or device_id in FACTORY_IDS:
            raise KeyStoreError("a real device id is required (not empty or UNPROVISIONED)")
        if not self._path:
            raise KeyStoreError("no key file configured")
        with self._lock:
            if device_id in self._keys and not rotate:
                raise KeyStoreError("a key already exists for this device; pass rotate to replace it (the device must be re-provisioned)")
            key = secrets.token_bytes(32)
            self._keys[device_id] = key.hex()
            self._path.parent.mkdir(parents=True, exist_ok=True)
            if self.load_error and self._path.exists():
                if keep_original(self._path) is None:        # the damaged file may still hold other devices' keys: never overwrite the only copy
                    self._keys.pop(device_id, None)
                    raise KeyStoreError("the existing key file is damaged and could not be set aside; move it away by hand first")
                self.load_error = None
            fd, tmp = tempfile.mkstemp(dir=str(self._path.parent), prefix=".keys-", suffix=".tmp")
            os.close(fd)
            try:
                write_private(tmp, json.dumps({"keys": self._keys}, indent=1).encode("utf-8"))        # owner-only BEFORE the keys are written (Windows ACL / POSIX 0600)
                os.replace(tmp, self._path)
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
            return key
