"""The installer's own sign-in: its service account (V1-MGR-06, V1-MGR-07).

The manager holds the Docker socket and can ask the hub for a one-time link that sets the owner's password,
so nothing may drive it without signing in. It cannot use Authelia for this: it is the tool that installs
and repairs Authelia. So it keeps one service account of its own, ``installer``, made on its first start,
with nothing for anyone to create by hand.

Three kinds of secret, all random with 256 bits of entropy, and all kept only as SHA-256 hashes (a slow
password hash adds nothing to a random secret of that length):

- one-time sign-in codes: printed in the manager's log on every start while no browser is signed in, and
  by ``signin-link``; each works once, within 24 hours, and gives the browser that uses it a session. Only
  the newest is valid: making one cancels any older code not yet used (B4), so links left in an old log, or
  in a snapshot rolled back to, sign nobody in.
- sessions: the browser's cookie holds the session id; this file holds its hash and when it ends.
- the API token, for scripts: made and printed once by ``api-token``; a new one replaces the old one.

They live in ``signin.json`` in the data directory, mode 0600, beside the secret store rather than in it:
the host commands run in a second process (``docker exec``) while the manager runs, and the secret store
is read, changed and saved whole by the install, so a change made by a command could be lost. Every
change here is a read, change and atomic write under an exclusive lock on ``signin.lock``; readers need
no lock because a write is a rename, so they see the old file or the new one. The secret store also goes
into backups, and a restored installation must not carry over who is signed in.
"""

import fcntl
import hashlib
import hmac
import json
import os
import secrets
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from manager.errors import InstallerError
from manager.state import SECRETS_MODE, write_atomic

ACCOUNT = "installer"
SIGNIN_FILE = "signin.json"
LOCK_FILE = "signin.lock"
CODE_LIFETIME = 24 * 3600
SESSION_LIFETIME = 30 * 24 * 3600
# A session's end moves forward when it is used, at most once an hour, so a busy screen does not write
# the file on every request.
RENEW_AFTER = 3600
MAX_CODES = 50
MAX_SESSIONS = 200
COOKIE = "ahi_installer_session"
SECRET_BYTES = 32


def _hash(secret: str) -> str:
    return "sha256:" + hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _matches(secret: str, stored: str) -> bool:
    # Constant time, so how long a refusal takes says nothing about how close a guess was.
    return hmac.compare_digest(_hash(secret).encode(), stored.encode())


def link_line(code: str, port: int, host: str | None = None) -> str:
    """The line the manager logs and ``signin-link`` prints. The manager runs in a container and cannot see
    the address people use to reach this machine, so the start command passes it in (``AHI_HOST_ADDRESS``).
    Without it, the line says to fill it in."""
    if host:
        return (
            f"Sign in to the installer: open http://{host}:{port}/manage/signin#{code} "
            "(the link works once, within 24 hours)"
        )
    return (
        f"Sign in to the installer: open http://<this machine>:{port}/manage/signin#{code} "
        "(replace <this machine> with this computer's name or address on your network; "
        "the link works once, within 24 hours)"
    )


class SignIn:
    def __init__(self, data_dir: Path, clock: Callable[[], float] = time.time) -> None:
        self.data_dir = Path(data_dir)
        self.clock = clock

    @property
    def path(self) -> Path:
        return self.data_dir / SIGNIN_FILE

    # Storage
    def _read(self) -> dict[str, Any]:
        if not self.path.exists():
            return {}
        if self.path.stat().st_mode & 0o077:
            self.path.chmod(SECRETS_MODE)
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise InstallerError("STATE_UNREADABLE", f"{SIGNIN_FILE}: {exc}") from exc
        if not isinstance(data, dict):
            raise InstallerError("STATE_UNREADABLE", f"{SIGNIN_FILE}: not a JSON object")
        return data

    @contextmanager
    def _change(self) -> Iterator[dict[str, Any]]:
        """Read, change and write back, holding the lock, so the manager and a host command never undo
        each other's changes."""
        try:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            lock = os.open(self.data_dir / LOCK_FILE, os.O_RDWR | os.O_CREAT, SECRETS_MODE)
        except OSError as exc:
            raise InstallerError("STATE_NOT_WRITABLE", f"{LOCK_FILE}: {exc}") from exc
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
            data = self._read()
            yield data
            self._prune(data)
            text = json.dumps(data, indent=2, sort_keys=True) + "\n"
            try:
                write_atomic(self.path, text, SECRETS_MODE)
            except OSError as exc:
                raise InstallerError("STATE_NOT_WRITABLE", f"{SIGNIN_FILE}: {exc}") from exc
        finally:
            os.close(lock)  # closing the descriptor releases the lock

    def _prune(self, data: dict[str, Any]) -> None:
        now = self.clock()
        codes = [c for c in data.get("codes", []) if c.get("expires", 0) > now]
        sessions = [s for s in data.get("sessions", []) if s.get("expires", 0) > now]
        data["codes"] = codes[-MAX_CODES:]
        data["sessions"] = sorted(sessions, key=lambda s: s.get("renewed", 0))[-MAX_SESSIONS:]

    def _ensure(self, data: dict[str, Any]) -> bool:
        if data.get("account"):
            return False
        data.update(
            version=1,
            account={"name": ACCOUNT, "created": datetime.fromtimestamp(self.clock(), UTC).isoformat()},
            token=None,
            codes=[],
            sessions=[],
        )
        return True

    # The account
    def has_account(self) -> bool:
        return bool(self._read().get("account"))

    def on_start(self) -> str | None:
        """Make the service account if there is none yet. While no browser is signed in, make a new sign-in
        code to log on every start, so a link lost with rotated logs never needs the host command. With a
        session, log nothing."""
        with self._change() as data:
            self._ensure(data)
            now = self.clock()
            if any(s.get("expires", 0) > now for s in data.get("sessions", [])):
                return None
            return self._add_code(data)

    # One-time codes
    def _add_code(self, data: dict[str, Any]) -> str:
        """A new code replaces every older one, so only the newest link printed can sign anyone in (B4)."""
        code = secrets.token_urlsafe(SECRET_BYTES)
        data["codes"] = [{"hash": _hash(code), "expires": self.clock() + CODE_LIFETIME}]
        return code

    def new_code(self) -> str:
        with self._change() as data:
            self._ensure(data)
            return self._add_code(data)

    def redeem(self, code: str) -> str:
        """Spend a one-time code and start a session. Wrong, used and expired codes are refused alike."""
        with self._change() as data:
            now = self.clock()
            found = None
            for entry in data.get("codes", []):
                if _matches(code, entry.get("hash", "")) and entry.get("expires", 0) > now:
                    found = entry
            if found is None:
                raise InstallerError("AUTH_CODE_INVALID")
            data["codes"].remove(found)
            session = secrets.token_urlsafe(SECRET_BYTES)
            data.setdefault("sessions", []).append(
                {"hash": _hash(session), "expires": now + SESSION_LIFETIME, "renewed": now}
            )
            return session

    # Sessions
    def _find_session(self, data: dict[str, Any], session: str) -> dict[str, Any] | None:
        now = self.clock()
        found = None
        for entry in data.get("sessions", []):
            if _matches(session, entry.get("hash", "")) and entry.get("expires", 0) > now:
                found = entry
        return found

    def check_session(self, session: str | None) -> str | None:
        """None when the session is not valid, "ok" when it is, "renew" when it is and its end should move
        forward (call renew, and set the cookie again)."""
        if not session:
            return None
        entry = self._find_session(self._read(), session)
        if entry is None:
            return None
        return "renew" if self.clock() - entry.get("renewed", 0) >= RENEW_AFTER else "ok"

    def renew(self, session: str) -> None:
        with self._change() as data:
            entry = self._find_session(data, session)
            if entry is not None:
                now = self.clock()
                entry.update(expires=now + SESSION_LIFETIME, renewed=now)

    def end_session(self, session: str | None) -> None:
        if not session:
            return
        with self._change() as data:
            entry = self._find_session(data, session)
            if entry is not None:
                data["sessions"].remove(entry)

    def end_all(self) -> None:
        """Sign out everywhere: every session ends, and every sign-in link not used yet stops working."""
        with self._change() as data:
            self._ensure(data)
            data["sessions"] = []
            data["codes"] = []

    # The API token
    def new_token(self) -> str:
        token = "ahi_" + secrets.token_urlsafe(SECRET_BYTES)
        with self._change() as data:
            self._ensure(data)
            created = datetime.fromtimestamp(self.clock(), UTC).isoformat()
            data["token"] = {"hash": _hash(token), "created": created}
        return token

    def check_token(self, token: str | None) -> bool:
        if not token:
            return False
        stored = (self._read().get("token") or {}).get("hash", "")
        return bool(stored) and _matches(token, stored)


class Attempts:
    """Failed sign-in attempts per client, in memory: after ``limit`` failures in ``window`` seconds,
    every attempt from that client is refused until the window has passed."""

    def __init__(self, limit: int = 10, window: float = 60, clock: Callable[[], float] = time.monotonic):
        self.limit, self.window, self.clock = limit, window, clock
        self._failures: dict[str, list[float]] = {}

    def _recent(self, client: str) -> list[float]:
        now = self.clock()
        recent = [t for t in self._failures.get(client, []) if now - t < self.window]
        if recent:
            self._failures[client] = recent
        else:
            self._failures.pop(client, None)
        return recent

    def check(self, client: str) -> None:
        if len(self._recent(client)) >= self.limit:
            raise InstallerError("AUTH_TOO_MANY_TRIES")

    def failed(self, client: str) -> None:
        self._failures.setdefault(client, []).append(self.clock())
