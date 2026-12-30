"""One shared password for the web page, kept hashed beside the config."""
import json
import os
import secrets
import time
from pathlib import Path

from werkzeug.security import check_password_hash, generate_password_hash

from ..config import ConfigError

MIN_LENGTH = 10
MAX_FAILURES, LOCK_SECONDS = 5, 60


def write_private(path: Path, text: str, mode=0o600):
    """Replace the file in one step, so a reader never sees half of it."""
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


class Auth:
    def __init__(self, config_dir: Path):
        self.path = config_dir / "web-auth.json"
        self.failures = {}  # address -> [count, time of last]

    def _load(self):
        try:
            return json.loads(self.path.read_text())
        except FileNotFoundError:
            return {}

    def set_password(self, password: str):
        if len(password) < MIN_LENGTH:
            raise ConfigError(f"use at least {MIN_LENGTH} characters for the password")
        # A new version signs out every existing session.
        write_private(self.path, json.dumps({
            "hash": generate_password_hash(password), "version": secrets.token_hex(16),
            "session_key": self._load().get("session_key") or secrets.token_hex(32)}))

    @property
    def session_key(self):
        key = self._load().get("session_key")
        if not key:
            raise ConfigError("no web password yet: run 'inv set-password'")
        return key

    @property
    def version(self):
        return self._load().get("version")

    def locked(self, address):
        count, last = self.failures.get(address, (0, 0))
        if time.monotonic() - last > LOCK_SECONDS:
            self.failures.pop(address, None)
            return False
        return count >= MAX_FAILURES

    def check(self, password, address) -> bool:
        stored = self._load().get("hash")
        if stored and check_password_hash(stored, password):
            self.failures.pop(address, None)
            return True
        count = self.failures.get(address, (0, 0))[0]
        self.failures[address] = (count + 1, time.monotonic())
        return False
