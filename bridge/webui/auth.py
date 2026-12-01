"""Web UI login: users, sessions, CSRF tokens (Milestone 4.46).

- Users live in ``users.json`` in the web UI's state folder (mode 0600),
  each with an scrypt hash. They are added, reset and removed on the
  master's command line (``python -m bridge.webui adduser NAME``), never
  through the web. A user added or reset there must choose a new password
  at first sign-in; the web UI only lets a user change their own password.
- A session remembers the salt of the password it signed in with. When
  the password changes (web or command line) or the user is removed, the
  user's sessions end at their next request.
- A session is a random token in an HttpOnly, SameSite=Strict cookie
  (Secure when served over HTTPS). Sessions live in memory only, expire
  after 8 hours, or 30 minutes idle.
- Every form carries the session's CSRF token; a POST without it is refused.
- Five failed logins for a user name lock it for 5 minutes.
"""

import hashlib
import hmac
import contextlib
import fcntl
import json
import os
import re
import tempfile
import secrets
import threading
import time
from pathlib import Path

USER_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1, "dklen": 32}
SESSION_LIFETIME = 8 * 3600
SESSION_IDLE = 30 * 60
MAX_FAILURES = 5
LOCKOUT = 5 * 60
MIN_PASSWORD = 12


class AuthError(Exception):
    pass


def _private_write(path, data):
    """Atomic 0600 write through a unique temporary file in the same folder
    (concurrent writers never share one, review 2026-12-01)."""

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as handle:  # mkstemp creates it 0600
            json.dump(data, handle, indent=2, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def hash_password(password, salt=None):
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, **SCRYPT)
    return {"salt": salt.hex(), "hash": digest.hex()}


def check_password(password, stored):
    digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(stored["salt"]), **SCRYPT)
    return hmac.compare_digest(digest.hex(), stored["hash"])


class Users:
    """users.json: {"schema_version": "1.0", "users": {name: {salt, hash}}}."""

    def __init__(self, path):
        self.path = Path(path)

    def _load(self):
        if not self.path.exists():
            return {"schema_version": "1.0", "users": {}}
        if self.path.is_symlink() or (self.path.stat().st_mode & 0o077):
            raise AuthError(f"{self.path} must be a private file (mode 0600, not a symlink).")
        return json.loads(self.path.read_text())

    @contextlib.contextmanager
    def _locked(self):
        """One writer at a time across processes (web UI and command line):
        an exclusive flock on users.json.lock around each read-modify-write."""

        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(self.path.with_name(self.path.name + ".lock"),
                     os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)  # releases the lock

    def add(self, name, password, must_change=False):
        """Add or reset a user. must_change: the user has to choose a new
        password at first sign-in (the command line sets it)."""

        if not USER_RE.fullmatch(name):
            raise AuthError("User names are lower case letters, digits, _ and -.")
        if len(password) < MIN_PASSWORD:
            raise AuthError(f"Passwords need at least {MIN_PASSWORD} characters.")
        entry = hash_password(password)
        if must_change:
            entry["must_change"] = True
        with self._locked():
            data = self._load()
            data["users"][name] = entry
            _private_write(self.path, data)

    def change_password(self, name, current, new):
        """A user's own change: the current password, then a new one. The
        current password is checked against the stored entry under the lock,
        so a concurrent command-line reset is never silently overwritten."""

        if len(new) < MIN_PASSWORD:
            raise AuthError(f"Passwords need at least {MIN_PASSWORD} characters.")
        if hmac.compare_digest(new.encode(), current.encode()):
            raise AuthError("Choose a password different from the current one.")
        entry = hash_password(new)
        with self._locked():
            data = self._load()
            stored = data["users"].get(name)
            if stored is None or not check_password(current, stored):
                raise AuthError("The current password is wrong.")
            data["users"][name] = entry
            _private_write(self.path, data)

    def state(self, name):
        """(salt, must_change) of a user; (None, False) if unknown or unreadable."""

        try:
            stored = self._load()["users"].get(name)
        except (AuthError, OSError, ValueError):
            return None, False
        if stored is None:
            return None, False
        return stored.get("salt"), bool(stored.get("must_change"))

    def remove(self, name):
        with self._locked():
            data = self._load()
            data["users"].pop(name, None)
            _private_write(self.path, data)

    def verify(self, name, password):
        stored = self._load()["users"].get(name)
        if stored is None:
            # Same work as a real check, so timing does not reveal names.
            check_password(password, hash_password("x" * MIN_PASSWORD))
            return False
        return check_password(password, stored)

    def names(self):
        return sorted(self._load()["users"])


class Sessions:
    def __init__(self, users, clock=time.monotonic):
        self.users = users
        self.clock = clock
        self._lock = threading.Lock()
        self._sessions = {}
        self._failures = {}

    def _check_lockout(self, name, now):
        with self._lock:
            count, since = self._failures.get(name, (0, now))
            if count >= MAX_FAILURES and now - since < LOCKOUT:
                raise AuthError("Too many failed logins; wait a few minutes.")

    def _failed(self, name, now):
        with self._lock:
            count, since = self._failures.get(name, (0, now))
            if now - since >= LOCKOUT:
                count, since = 0, now
            self._failures[name] = (count + 1, since)

    def _new_session(self, name, now):
        token = secrets.token_urlsafe(32)
        salt, _ = self.users.state(name)
        with self._lock:
            self._failures.pop(name, None)
            self._sessions[token] = {"user": name, "created": now, "seen": now, "salt": salt,
                                     "csrf": secrets.token_urlsafe(32)}
        return token

    def login(self, name, password):
        now = self.clock()
        self._check_lockout(name, now)
        if not self.users.verify(name, password):
            self._failed(name, now)
            raise AuthError("Wrong user name or password.")
        return self._new_session(name, now)

    def change_password(self, token, current, new):
        """The signed-in user changes their own password. Every session of
        the user ends; the caller gets a new session token. A wrong current
        password counts as a failed login (same lockout)."""

        session = self.get(token)
        if session is None:
            raise AuthError("Sign in again.")
        name, now = session["user"], self.clock()
        self._check_lockout(name, now)
        try:
            self.users.change_password(name, current, new)
        except AuthError as error:
            if str(error) == "The current password is wrong.":
                self._failed(name, now)
            raise
        with self._lock:
            for other, value in list(self._sessions.items()):
                if value["user"] == name:
                    del self._sessions[other]
        return self._new_session(name, now)

    def _live(self, session, now):
        """Not expired, and the user's password is still the one it signed in with."""

        if now - session["created"] > SESSION_LIFETIME or now - session["seen"] > SESSION_IDLE:
            return False
        salt, _ = self.users.state(session["user"])
        return salt is not None and hmac.compare_digest(str(salt), str(session.get("salt")))

    def get(self, token):
        if not token:
            return None
        now = self.clock()
        with self._lock:
            session = self._sessions.get(token)
            if session is None:
                return None
            if not self._live(session, now):
                del self._sessions[token]
                return None
            session["seen"] = now
            view = dict(session)
            view.pop("flash", None)  # read only through pop_flash
            view.pop("salt", None)
        view["must_change"] = self.users.state(view["user"])[1]
        return view

    def set_flash(self, token, flash):
        """Keep one message for this session's next page (pending-cleanup UI
        spec, section 8). Session-scoped: it goes with logout or expiry."""

        with self._lock:
            session = self._sessions.get(token)
            if session is not None:
                session["flash"] = flash

    def pop_flash(self, token):
        """The session's message, once: a reload shows it no more."""

        with self._lock:
            session = self._sessions.get(token)
            return session.pop("flash", None) if session is not None else None

    def logout(self, token):
        with self._lock:
            self._sessions.pop(token, None)

    def active_users(self):
        """Users with at least one live session (expired ones are dropped)."""

        now = self.clock()
        with self._lock:
            for token, session in list(self._sessions.items()):
                if not self._live(session, now):
                    del self._sessions[token]
            return {s["user"] for s in self._sessions.values()}

    @staticmethod
    def csrf_ok(session, value):
        return bool(session and value) and hmac.compare_digest(session["csrf"], value)
