"""API keys for the live API and MCP server, and their rate limit.

    python -m recorder.apikeys create <name>     # prints the key once
    python -m recorder.apikeys list
    python -m recorder.apikeys revoke <name>

Keys are kept as SHA-256 hashes in ``DATA_DIR/api_keys.json``. The running
service notices changes to the file, so no restart is needed.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import logging
import math
import os
import secrets
import sys
import threading
import time
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path

from .config import load_dotenv

log = logging.getLogger(__name__)

KEY_PREFIX = "tfr_"
KEYS_FILE = "api_keys.json"
RATE_PER_MINUTE = 120


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


class KeyStore:
    """The keys file. The server and the command line each use their own instance."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._stamp: tuple | None = None
        self._entries: list[dict] = []

    def create(self, name: str) -> str:
        """A new key called *name*; only its hash is stored. ``ValueError`` if empty or taken."""
        name = name.strip()
        if not name:
            raise ValueError("a key needs a name")
        entries = self._read()
        if any(e["name"] == name for e in entries):
            raise ValueError(f"a key called {name!r} already exists")
        key = KEY_PREFIX + secrets.token_urlsafe(32)
        created = datetime.now(tz=timezone.utc).isoformat(timespec="seconds")
        self._write([*entries, {"name": name, "hash": _hash(key), "created_at": created}])
        return key

    def revoke(self, name: str) -> bool:
        entries = self._read()
        kept = [e for e in entries if e["name"] != name]
        if len(kept) == len(entries):
            return False
        self._write(kept)
        return True

    def list(self) -> list[dict]:
        return [{"name": e["name"], "created_at": e["created_at"]} for e in self._read()]

    def verify(self, key: str) -> str | None:
        """The name of *key*, or None. An unreadable keys file refuses every key."""
        digest = _hash(key)
        for entry in self._current():
            if hmac.compare_digest(entry["hash"], digest):
                return entry["name"]
        return None

    def _current(self) -> list[dict]:
        """The entries, re-read only when the file has changed."""
        with self._lock:
            try:
                st = self._path.stat()
                stamp = (st.st_ino, st.st_mtime_ns, st.st_size)
            except OSError:
                stamp = None
            if stamp != self._stamp:
                try:
                    self._entries = self._read()
                except ValueError as exc:
                    log.error("%s: no API key is accepted until it is fixed", exc)
                    self._entries = []
                self._stamp = stamp
            return self._entries

    def _read(self) -> list[dict]:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            return [
                {"name": str(e["name"]), "hash": str(e["hash"]), "created_at": str(e["created_at"])}
                for e in data["keys"]
            ]
        except FileNotFoundError:
            return []
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ValueError(f"cannot read {self._path} ({exc})") from exc

    def _write(self, entries: list[dict]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_name(self._path.name + ".tmp")
        tmp.unlink(missing_ok=True)
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
            json.dump({"keys": entries}, f)
        if os.geteuid() == 0:  # e.g. a root shell: the service user must still be able to read it
            owner = os.stat(self._path.parent)
            os.chown(tmp, owner.st_uid, owner.st_gid)
        os.replace(tmp, self._path)


class RateLimiter:
    """At most *per_minute* requests per key name in each one-minute window."""

    def __init__(self, per_minute: int = RATE_PER_MINUTE, clock: Callable[[], float] = time.monotonic) -> None:
        self._per_minute = per_minute
        self._clock = clock
        self._lock = threading.Lock()
        self._windows: dict[str, tuple[float, int]] = {}  # name -> (start, requests)

    def hit(self, name: str) -> int | None:
        """Count a request. None when allowed, else the seconds to wait."""
        with self._lock:
            now = self._clock()
            start, used = self._windows.get(name, (now, 0))
            if now - start >= 60:
                start, used = now, 0
            if used >= self._per_minute:
                return max(1, math.ceil(start + 60 - now))
            self._windows[name] = (start, used + 1)
            return None


def key_from_headers(headers: Mapping[str, str]) -> str | None:
    """The key in ``Authorization: Bearer`` or ``X-API-Key`` (*headers* must ignore case)."""
    scheme, _, value = headers.get("authorization", "").partition(" ")
    if scheme.lower() == "bearer" and value.strip():
        return value.strip()
    return headers.get("x-api-key") or None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Manage the API keys of the live API and MCP server.")
    parser.add_argument("--data-dir", type=Path, help="the service's data directory (default: DATA_DIR, or ./data)")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("create", help="make a key and print it once").add_argument("name")
    commands.add_parser("list", help="show key names")
    commands.add_parser("revoke", help="delete a key").add_argument("name")
    args = parser.parse_args(argv)

    data_dir = args.data_dir
    if data_dir is None:
        load_dotenv()
        data_dir = Path(os.environ.get("DATA_DIR") or "data")
    store = KeyStore(data_dir / KEYS_FILE)
    try:
        if args.command == "create":
            key = store.create(args.name)
            print(f"Key {args.name!r} (shown only now):\n{key}")
        elif args.command == "revoke":
            if not store.revoke(args.name):
                print(f"No key called {args.name!r}", file=sys.stderr)
                return 1
            print(f"Revoked {args.name!r}")
        else:
            for entry in store.list():
                print(f"{entry['created_at']}  {entry['name']}")
    except (ValueError, OSError) as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
