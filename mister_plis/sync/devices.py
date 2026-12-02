"""The clients that sync with this server (docs/CLIENT_PLAN.md §4.2).

``<instance>/secrets/devices.json`` (FORMATS.md §19): each device has a name, the account it belongs to, and the
SHA-256 of its token — the token itself (``mpd_…``) is given to the client once and never kept here. A device may do its
person's everyday work through the sync API, never change the lab's settings. Removing a device, or its account, ends
its sync at once.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import threading
import time
from pathlib import Path

from ..accounts import _read, _write_private
from ..errors import ToolError
from . import DEVICE_PREFIX

FORMAT = 1
SEEN_EVERY = 300  # seconds: how often a device's "last synced" is written
UNUSED_DAYS = 180  # a device that hasn't synced for this long is forgotten: its person pairs it again


def clean_device_name(name: str) -> str:
    name = " ".join(str(name or "").split())[:60]
    if not name:
        raise ToolError("Give this computer a name, as it will be listed on the server.")
    return name


def short_name(name: str) -> str:
    """The device's name as it goes into the ids of the jobs it makes: lower-case letters, digits and "-"."""
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return (s[:16].strip("-") or "client")


class Devices:
    def __init__(self, secrets_path: Path):
        self.file = secrets_path / "devices.json"
        self.lock = threading.RLock()

    @staticmethod
    def _key(token: str) -> str:
        return hashlib.sha256(str(token).encode("utf-8")).hexdigest()

    def _all(self) -> list[dict]:
        return [d for d in _read(self.file, "devices") if d.get("id") and d.get("sha256")]

    def _save(self, items: list[dict]) -> None:
        _write_private(self.file, {"format": FORMAT, "devices": items})

    def add(self, name: str, person: str, account: str, role: str, platform: str = "") -> tuple[str, dict]:
        """A new device of ``person``; returns (its token, the device). The token is shown to the client only now."""
        name = clean_device_name(name)
        token = DEVICE_PREFIX + secrets.token_urlsafe(32)
        with self.lock:
            items = self._all()
            taken = {d.get("short") for d in items}
            short, n = short_name(name), 2
            while short in taken:  # two clients never make the same job ids
                short, n = f"{short_name(name)[:13]}-{n}", n + 1
            dev = {"id": secrets.token_hex(8), "name": name, "short": short, "person": person, "account": account,
                   "role": role, "platform": str(platform or "")[:40], "sha256": self._key(token), "added": time.time(),
                   "last_seen": None}
            items.append(dev)
            self._save(items)
        return token, self.public(dev)

    @staticmethod
    def public(d: dict) -> dict:
        return {k: d.get(k) for k in ("id", "name", "short", "person", "account", "role", "platform", "added", "last_seen")}

    def lookup(self, token: str) -> dict | None:
        if not str(token or "").startswith(DEVICE_PREFIX):
            return None
        key = self._key(token)
        with self.lock:
            items = self._all()
            for d in items:
                if hmac.compare_digest(d["sha256"], key):
                    if time.time() - float(d.get("last_seen") or d.get("added") or 0) > UNUSED_DAYS * 86400:
                        self._save([x for x in items if x is not d])  # unused for half a year: expired
                        return None
                    if not d.get("last_seen") or time.time() - d["last_seen"] > SEEN_EVERY:
                        d["last_seen"] = time.time()
                        self._save(items)
                    return d
        return None

    def list(self, account: str | None = None, person: str | None = None) -> list[dict]:
        out = [self.public(d) for d in self._all()
               if (account is None or d.get("account") == account) and (person is None or d.get("person") == person)]
        return sorted(out, key=lambda d: d.get("added") or 0)

    def remove(self, device_id: str) -> dict | None:
        with self.lock:
            items = self._all()
            gone = next((d for d in items if d["id"] == device_id), None)
            if gone:
                self._save([d for d in items if d["id"] != device_id])
        return self.public(gone) if gone else None

    def remove_account(self, account: str = "", person: str = "") -> int:
        """Every device of an account that was removed (or, without accounts, of a name)."""
        with self.lock:
            items = self._all()
            keep = [d for d in items if not ((account and d.get("account") == account) or (person and not account and d.get("person") == person))]
            if len(keep) != len(items):
                self._save(keep)
        return len(items) - len(keep)
