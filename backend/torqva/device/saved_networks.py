"""Saved Wi-Fi networks.

Saved networks are a HOST-side convenience list: a name plus, optionally, a password kept encrypted at rest so one click can switch to it. The board itself holds
exactly one working network (and one staged trial) in its NVS; that is a firmware fact and is not changed here. Consequences stated plainly:

* "Saved" never means "the board knows it". A saved network is sent to the board only when you press Connect on it, through the existing staged switch.
* The password is encrypted with a key kept in the secrets directory (outside the repository), is never returned by any endpoint, never written to a log,
  an audit record, a backup or an export. If the key is lost the password is simply asked for again.
* "Previously working network" is read from the staged-switch job history (the last COMMITTED job per network), not guessed.

This computer's own Wi-Fi is handled by ``laptop_wifi.py`` / ``laptop_follow.py``: a switch to a saved network moves this computer to it as well, and back if it fails.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from pathlib import Path

from torqva.access.file_acl import write_private
from typing import Any, Callable, Dict, List, Optional, Tuple

SSID_MAX = 32
_BAD_SSID = re.compile(r"[\x00-\x1f\x7f\"\\]")


class NetworkError(ValueError):
    def __init__(self, code: str, message: str, status: int = 422):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def validate_ssid(ssid: str) -> str:
    s = (ssid or "").strip()
    if not (1 <= len(s.encode("utf-8")) <= SSID_MAX) or _BAD_SSID.search(s):
        raise NetworkError("BAD_SSID", "the network name must be 1 to 32 bytes with no control characters, quotes or backslashes")
    return s


class SavedNetworks:
    def __init__(self, path: Optional[str], secrets_dir: Path, clock: Callable[[], float] = time.time):
        self.path = Path(path) if path else None
        self.secrets_dir = Path(secrets_dir)
        self._clock = clock
        self._lock = threading.RLock()
        self._items: List[Dict[str, Any]] = []
        self._fernet = None
        if self.path and self.path.exists():
            try:
                d = json.loads(self.path.read_text(encoding="utf-8"))
                self._items = [x for x in d.get("networks", []) if isinstance(x, dict) and x.get("ssid")]
            except (OSError, ValueError):
                self._items = []

    # ---------------------------------------------------------------- encryption
    def _key(self):
        if self._fernet is None:
            from cryptography.fernet import Fernet
            kp = self.secrets_dir / "network_vault.key"
            try:
                key = kp.read_bytes()
            except OSError:
                self.secrets_dir.mkdir(parents=True, exist_ok=True)
                key = Fernet.generate_key()
                if kp.exists():                                       # created by a concurrent caller between the read and now: use theirs
                    key = kp.read_bytes()
                else:
                    write_private(kp, key)                           # owner-only before the key is written (Windows ACL / POSIX 0600)
            self._fernet = Fernet(key)
        return self._fernet

    def _save(self) -> None:
        if not self.path:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"version": 1, "networks": self._items}, indent=1), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            pass

    @staticmethod
    def _public(x: Dict[str, Any]) -> Dict[str, Any]:
        """Everything about a saved network EXCEPT its password (and the ciphertext)."""
        return {"id": x["id"], "ssid": x["ssid"], "has_password": bool(x.get("enc")), "created": x.get("created"), "updated": x.get("updated"), "last_attempt": x.get("last_attempt")}

    # ---------------------------------------------------------------- API
    def list(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [self._public(x) for x in self._items]

    def save(self, ssid: str, password: Optional[str]) -> Dict[str, Any]:
        """Add a network, or update the one with the same name. An empty password on update keeps the stored one."""
        ssid = validate_ssid(ssid)
        if password is not None and password != "" and not (8 <= len(password.encode("utf-8")) <= 63):
            raise NetworkError("BAD_PASSWORD", "a WPA password is 8 to 63 characters")
        with self._lock:
            x = next((i for i in self._items if i["ssid"] == ssid), None)
            now = self._clock()
            if x is None:
                x = {"id": uuid.uuid4().hex[:10], "ssid": ssid, "created": now}
                self._items.append(x)
            if password:
                x["enc"] = self._key().encrypt(password.encode("utf-8")).decode("ascii")
            x["updated"] = now
            self._save()
            return self._public(x)

    def remove(self, net_id: str) -> bool:
        with self._lock:
            n = len(self._items)
            self._items = [i for i in self._items if i["id"] != net_id]
            if len(self._items) != n:
                self._save()
                return True
            return False

    def credentials(self, net_id: str) -> Tuple[str, Optional[str]]:
        """(ssid, password) for an internal switch. The password is None when it was saved without one or cannot be decrypted. Never exposed over HTTP."""
        with self._lock:
            x = next((i for i in self._items if i["id"] == net_id), None)
            if x is None:
                raise NetworkError("NOT_FOUND", "no such saved network", 404)
            pw = None
            if x.get("enc"):
                try:
                    pw = self._key().decrypt(x["enc"].encode("ascii")).decode("utf-8")
                except Exception:                                       # noqa: BLE001 - key lost or file damaged: ask again
                    pw = None
            return x["ssid"], pw

    def note_attempt(self, net_id: str, job_id: str) -> None:
        with self._lock:
            x = next((i for i in self._items if i["id"] == net_id), None)
            if x:
                x["last_attempt"] = {"job": job_id, "at": self._clock()}
                self._save()

    def view(self, active_ssid: Optional[str], jobs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Saved networks with the active one marked and each one's last switch result taken from the job history."""
        out = []
        for x in self.list():
            mine = [j for j in jobs if j.get("kind") == "network_switch" and j.get("ssid") == x["ssid"]]
            last = max(mine, key=lambda j: j.get("created_at") or 0, default=None)
            worked = max((j for j in mine if j.get("state") == "COMMITTED"), key=lambda j: j.get("updated_at") or 0, default=None)
            out.append({**x, "active": bool(active_ssid and x["ssid"] == active_ssid),
                        "last_result": None if not last else {"state": last.get("state"), "at": last.get("updated_at"), "detail": (last.get("detail") or "")[:160]},
                        "last_worked_at": None if not worked else worked.get("updated_at")})
        return out

    def previous_working(self, active_ssid: Optional[str], jobs: List[Dict[str, Any]]) -> Optional[str]:
        """The most recent network (other than the active one) that a staged switch committed on the board."""
        done = [j for j in jobs if j.get("kind") == "network_switch" and j.get("state") == "COMMITTED" and j.get("ssid") != active_ssid]
        return max(done, key=lambda j: j.get("updated_at") or 0, default={}).get("ssid") or None
