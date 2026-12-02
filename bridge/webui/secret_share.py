"""Owner-only Secret Share links for a panel's generated password (aaPanel,
CyberPanel), on saved servers and temporary connections alike.

Flow (one share per plan and generation, never minted twice):

1. prepare(): before an Apply that installs a panel, a one-use RSA-3072 key
   pair is made in a private, owner-scoped folder. Only the public key goes
   to the server (in the run bundle).
2. On the server, after the panel's login is verified, the root-only
   password file is encrypted to that public key (RSA-OAEP-SHA256) and
   returned as the private result file ``panel-secret.enc``. It never
   reaches the run folder, the terminal or a log on this machine.
3. complete(): the password is decrypted in memory, encrypted again in
   Secret Share's v1 format (AES-256-GCM, 12-byte IV prefix, associated data
   ``secret-share:v1:secret``, base64url), and posted over verified HTTPS.
   The private key is deleted whatever happens. The link is kept only in
   the private record, for the recorded owner.

A record is created once (exclusive create) and moves pending -> creating
-> ready | failed. A record found in "creating" (an interrupted attempt) or
in a final state is never retried, so a retry or refresh cannot mint a
duplicate. Any failure leaves the root-only password file as the fallback.

Recovery (renew): only the recorded owner, and only when the link failed,
expired, or the service no longer offers it (all reveals used, revoked),
starts a new generation: a new one-use key, and the server seals the same
stored password again (never a new one). The earlier generation is kept in
the record's history without its link or revocation token.

Every link asks Secret Share for a 24-hour expiry (TTL) and at most 10
reveals (REVEAL_LIMIT); the service enforces both (checked against its
source, 2026-12-01: expiry on every operation, reveals counted in one write
transaction).
"""

import base64
import contextlib
import fcntl
import json
import os
import re
import secrets
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

SERVICE = "https://secret.vivekshyamm.com"
REVEAL_LIMIT = 10
TTL = 86400
TIMEOUT = 15
PRIVATE_FILE = "panel-secret.enc"
PANELS = ("aapanel", "cyberpanel")
PLAN_ID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")
LINK_RE = re.compile(r"^https://[A-Za-z0-9.-]+(:[0-9]{1,5})?/#v1\.[A-Za-z0-9_-]{43}\.[A-Za-z0-9_-]{43}$")
FINAL = {"ready", "failed"}
FAILURES = {
    "timeout": "The Secret Share service did not answer in time.",
    "tls": "The Secret Share service's HTTPS certificate could not be verified.",
    "refused": "The Secret Share service refused the request.",
    "network": "The Secret Share service could not be reached.",
    "invalid": "The Secret Share service gave an unexpected answer.",
    "decrypt": "The encrypted password from the server could not be read.",
    "interrupted": "An earlier attempt was interrupted; no second link was made.",
    "not_delivered": "The server did not return an encrypted password, so no link was made.",
    "not_started": "The request for a new link did not start; nothing was read on the server.",
}
SERVICE_STATES = {"available", "redeemed", "expired", "revoked", "missing"}
# A stored expiry (milliseconds) is shown only inside this range.
EXPIRY_MIN = 1_600_000_000_000
EXPIRY_MAX = 4_102_444_800_000  # 2100-01-01


def b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def valid_expiry(value, now_ms=None):
    """A millisecond timestamp in range (and, given now, no more than the
    share's lifetime ahead, with a minute's clock skew)."""

    if type(value) is not int or not EXPIRY_MIN <= value <= EXPIRY_MAX:
        return False
    return now_ms is None or now_ms - 60_000 <= value <= now_ms + (TTL + 60) * 1000


def seal_v1(plaintext, key=None, iv=None):
    """Secret Share v1 (public/crypto.mjs encryptSecret, no passphrase):
    returns (ciphertext, material)."""

    if not 1 <= len(plaintext) <= 8192:
        raise ValueError("secret size")
    key = key or secrets.token_bytes(32)
    iv = iv or secrets.token_bytes(12)
    sealed = AESGCM(key).encrypt(iv, bytes(plaintext), b"secret-share:v1:secret")
    return b64url(iv + sealed), b64url(key)


class ShareStore:
    def __init__(self, root, service=SERVICE, context=None, timeout=TIMEOUT):
        self.root = Path(root)
        self.service = service.rstrip("/")
        self.context = context  # None: the system's verified default
        self.timeout = timeout
        self.lock = threading.RLock()
        self._held = {}         # plan ID -> (depth, file descriptor) of its file lock
        self._instance = None   # this controller's shared lock on the folder

    # --- locking ---------------------------------------------------------------
    #
    # One controller process at a time changes a record: every change holds
    # the plan's file lock (root/.<plan ID>.lock) as well as this object's
    # lock, so two web UI services that share this folder never interleave.

    def _root(self):
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.root, 0o700)
        return self.root

    @contextlib.contextmanager
    def _guard(self, plan_id):
        if not PLAN_ID_RE.fullmatch(plan_id):
            raise ValueError("Invalid plan ID.")
        with self.lock:
            depth, fd = self._held.get(plan_id, (0, None))
            if depth == 0:
                fd = os.open(self._root() / f".{plan_id}.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX)
                except BaseException:
                    os.close(fd)
                    raise
            self._held[plan_id] = (depth + 1, fd)
            try:
                yield
            finally:
                depth, fd = self._held[plan_id]
                if depth == 1:
                    del self._held[plan_id]
                    fcntl.flock(fd, fcntl.LOCK_UN)
                    os.close(fd)
                else:
                    self._held[plan_id] = (depth - 1, fd)

    def attach(self):
        """Join the folder as one running controller (a shared lock held for
        this object's life). Only a controller that is alone may clean up
        links that a restart left half made: when another controller holds
        its lock, those records may be its runs in progress, so nothing is
        touched. Returns the plan IDs it retired."""

        if self._instance is not None:
            return []
        handle = open(os.open(self._root() / ".controllers.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600),
                      "rb", buffering=0)
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            alone = True
        except BlockingIOError:
            alone = False
            fcntl.flock(handle, fcntl.LOCK_SH)
        self._instance = handle
        retired = []
        try:
            if alone:
                retired = self.recover_orphans()
        finally:
            if alone:
                fcntl.flock(handle, fcntl.LOCK_SH)  # from now on, others may join
        return retired

    def recover_orphans(self):
        """Pending or half-made links whose run cannot deliver any more (this
        controller restarted): their keys are deleted and they fail as
        "interrupted", so the owner sees why and can make a new link. Call
        only while holding the folder alone (attach)."""

        retired = []
        for folder in sorted(self._root().iterdir()):
            if not folder.is_dir() or folder.is_symlink() or not PLAN_ID_RE.fullmatch(folder.name):
                continue
            with self._guard(folder.name):
                record = self._load(folder.name)
                if record is not None and record.get("state") in ("pending", "creating"):
                    for name in ("key.pem", "public.pem"):
                        (folder / name).unlink(missing_ok=True)
                    self._fail(folder.name, record, "interrupted")
                    retired.append(folder.name)
        return retired

    def detach(self):
        if self._instance is not None:
            self._instance.close()
            self._instance = None

    def _dir(self, plan_id, create=False):
        if not PLAN_ID_RE.fullmatch(plan_id):
            raise ValueError("Invalid plan ID.")
        if create:
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(self.root, 0o700)
            (self.root / plan_id).mkdir(mode=0o700, exist_ok=True)
        return self.root / plan_id

    @staticmethod
    def _write_new(path, data):
        """Create a new private file; a partly written one is removed. An
        existing file is never touched (exclusive create)."""

        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
        except BaseException:
            Path(path).unlink(missing_ok=True)
            raise

    def _replace(self, plan_id, record):
        folder = self._dir(plan_id)
        temporary = folder / ".record.json.tmp"
        temporary.unlink(missing_ok=True)
        self._write_new(temporary, json.dumps(record).encode())
        os.replace(temporary, folder / "record.json")

    def _load(self, plan_id):
        path = self._dir(plan_id) / "record.json"
        if path.is_symlink() or not path.is_file():
            return None
        try:
            record = json.loads(path.read_text())
        except (OSError, ValueError):
            return None
        return record if isinstance(record, dict) else None

    # --- steps -----------------------------------------------------------------

    def prepare(self, plan_id, owner, connection, target, panel=None):
        """The public key file for this plan's run (made once, reused)."""

        with self._guard(plan_id):
            existed = self._dir(plan_id).is_dir()
            folder = self._dir(plan_id, create=True)
            record = self._load(plan_id)
            public = folder / "public.pem"
            if record is not None:
                if (record.get("state") == "pending" and record.get("owner") == owner
                        and public.is_file() and (folder / "key.pem").is_file()):
                    return public
                return None  # already used or not this owner's: no new key
            fresh = {"plan_id": plan_id, "owner": owner, "connection": connection, "target": target,
                     "state": "pending", "created": int(time.time()), "generation": 1}
            if panel in PANELS:
                fresh["panel"] = panel
            return self._new_keys(folder, fresh, new_record=True, remove_folder=not existed)

    def _new_keys(self, folder, record, new_record, remove_folder=False):
        """A fresh key pair and the pending record; on any failure only what
        this attempt wrote is removed."""

        public = folder / "public.pem"
        created = []
        try:
            key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
            for path, data in (
                    (folder / "key.pem", key.private_bytes(
                        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                        serialization.NoEncryption())),
                    (public, key.public_key().public_bytes(
                        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))):
                self._write_new(path, data)
                created.append(path)
            if new_record:
                self._write_new(folder / "record.json", json.dumps(record).encode())
                created.append(folder / "record.json")
            else:
                self._replace(folder.name, record)
        except BaseException:
            for path in reversed(created):
                path.unlink(missing_ok=True)
            if remove_folder:
                try:
                    folder.rmdir()  # only if this attempt made it and it is empty
                except OSError:
                    pass
            raise
        return public

    @staticmethod
    def status(record, now_ms=None):
        """What the owner's report shows: ready, expired, failed, pending
        (being made) or None (no record)."""

        if not isinstance(record, dict):
            return None
        state = record.get("state")
        if state == "ready":
            expires, link = record.get("expires_at"), record.get("link")
            if not valid_expiry(expires) or not isinstance(link, str) or not LINK_RE.fullmatch(link):
                return "failed"  # a malformed record never shows a link
            now_ms = time.time() * 1000 if now_ms is None else now_ms
            return "ready" if now_ms < expires else "expired"
        if state == "failed":
            return "failed"
        return "pending" if state in ("pending", "creating") else None

    def renew(self, plan_id, owner, connection=None, still_available=None, now_ms=None):
        """A new generation for the recorded owner (see the module text).
        still_available(record) -> bool asks the service about a link that
        has not expired by the clock. Returns the new public key path;
        raises ValueError with the reason otherwise."""

        with self._guard(plan_id):
            record = self.for_owner(plan_id, owner)
            if record is None:
                raise ValueError("Only the user who installed the panel can make a new password link.")
            state = self.status(record, now_ms)
            if state == "pending":
                raise ValueError("A password link is being made for this plan; reload the report in a moment.")
        if state == "ready" and (still_available is None or still_available(record)):
            raise ValueError("The current password link still works; use it until it expires.")
        with self._guard(plan_id):
            record = self.for_owner(plan_id, owner)
            if record is None or self.status(record, now_ms) != state:
                raise ValueError("The password link changed meanwhile; reload the report.")
            folder = self._dir(plan_id)
            for name in ("key.pem", "public.pem"):
                (folder / name).unlink(missing_ok=True)
            history = list(record.get("history") or [])[-9:]
            history.append({"generation": record.get("generation", 1), "state": state,
                            "reason": record.get("reason"), "expires_at": record.get("expires_at"),
                            "ended": int(time.time())})
            fresh = {k: record[k] for k in ("plan_id", "owner", "target", "panel") if k in record}
            fresh.update(connection=connection, state="pending", created=int(time.time()),
                         generation=int(record.get("generation", 1)) + 1, history=history)
            return self._new_keys(folder, fresh, new_record=False)

    def complete(self, plan_id, blob):
        """Create the share from the server's encrypted password. Returns the
        final state; never posts twice for one plan."""

        with self._guard(plan_id):
            record = self._load(plan_id)
            if record is None:
                return None
            if record.get("state") in FINAL:
                return record["state"]
            if record.get("state") == "creating":
                return self._fail(plan_id, record, "interrupted")
            record["state"] = "creating"
            self._replace(plan_id, record)
        # Outside the lock: the network call may take up to the timeout.
        password = bytearray()
        try:
            try:
                key = serialization.load_pem_private_key(
                    (self._dir(plan_id) / "key.pem").read_bytes(), password=None)
                password = bytearray(key.decrypt(blob, padding.OAEP(
                    mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None)))
                while password and password[-1:] in (b"\n", b"\r"):
                    password.pop()
                if not password:
                    raise ValueError("empty")
                ciphertext, material = seal_v1(password)
            except Exception:
                return self._fail(plan_id, record, "decrypt")
            finally:
                for name in ("key.pem", "public.pem"):
                    (self._dir(plan_id) / name).unlink(missing_ok=True)
            reason, answer = self._post(ciphertext)
            if reason:
                return self._fail(plan_id, record, reason)
            link = f"{self.service}/#v1.{answer['id']}.{material}"
            if not LINK_RE.fullmatch(link):
                return self._fail(plan_id, record, "invalid")
            with self._guard(plan_id):
                record.update(state="ready", link=link, revoke_token=answer["revokeToken"],
                              expires_at=answer["expiresAt"], reveal_limit=REVEAL_LIMIT, ttl=TTL)
                self._replace(plan_id, record)
            return "ready"
        finally:
            for i in range(len(password)):
                password[i] = 0

    def retire(self, plan_id, reason="not_delivered"):
        """No encrypted password came back (or no run started): delete the
        pending key so a late envelope can never be opened. Final states are
        left alone. Returns the state, or None without a record."""

        with self._guard(plan_id):
            record = self._load(plan_id)
            if record is None:
                return None
            if record.get("state") in FINAL:
                return record["state"]
            for name in ("key.pem", "public.pem"):
                (self._dir(plan_id) / name).unlink(missing_ok=True)
            return self._fail(plan_id, record, reason)

    def _fail(self, plan_id, record, reason):
        with self._guard(plan_id):
            record.update(state="failed", reason=reason)
            record.pop("link", None)
            self._replace(plan_id, record)
        return "failed"

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        """A redirect is an error: the ciphertext is posted only to the
        configured service, never re-sent or downgraded elsewhere."""

        def redirect_request(self, *args, **kwargs):
            return None

    def _post(self, ciphertext):
        body = json.dumps({"ciphertext": ciphertext, "ttl": TTL, "revealLimit": REVEAL_LIMIT}).encode()
        request = urllib.request.Request(f"{self.service}/api/create", data=body, method="POST",
                                         headers={"Content-Type": "application/json"})
        if not self.service.startswith("https://"):
            return "tls", None
        context = self.context or ssl.create_default_context()
        opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=context), self._NoRedirect())
        try:
            with opener.open(request, timeout=self.timeout) as response:
                if response.status != 201:
                    return "refused", None
                answer = json.loads(response.read(4096))
        except urllib.error.HTTPError as error:
            error.close()
            return "refused", None
        except urllib.error.URLError as error:
            if isinstance(error.reason, ssl.SSLError):
                return "tls", None
            if isinstance(error.reason, (socket.timeout, TimeoutError)):
                return "timeout", None
            return "network", None
        except ssl.SSLError:
            return "tls", None
        except (socket.timeout, TimeoutError):
            return "timeout", None
        except (OSError, ValueError):
            return "invalid", None
        if not (isinstance(answer, dict) and isinstance(answer.get("id"), str) and TOKEN_RE.fullmatch(answer["id"])
                and isinstance(answer.get("revokeToken"), str) and TOKEN_RE.fullmatch(answer["revokeToken"])
                and valid_expiry(answer.get("expiresAt"), time.time() * 1000)):
            return "invalid", None
        return None, answer

    def remote_state(self, record):
        """The service's state of a ready link (available, redeemed, expired,
        revoked, missing), or None when it cannot be asked. Only the link's
        ID is sent, never its key."""

        link = record.get("link") if isinstance(record, dict) else None
        if not isinstance(link, str) or not LINK_RE.fullmatch(link) or not self.service.startswith("https://"):
            return None
        share_id = link.rsplit("#v1.", 1)[1].split(".")[0]
        request = urllib.request.Request(f"{self.service}/api/status", data=json.dumps({"id": share_id}).encode(),
                                         method="POST", headers={"Content-Type": "application/json"})
        context = self.context or ssl.create_default_context()
        opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=context), self._NoRedirect())
        try:
            with opener.open(request, timeout=self.timeout) as response:
                answer = json.loads(response.read(4096)) if response.status == 200 else None
        except (urllib.error.URLError, ssl.SSLError, OSError, ValueError):
            return None
        state = answer.get("state") if isinstance(answer, dict) else None
        return state if state in SERVICE_STATES else None

    def still_available(self, record):
        """For renew: a link the service cannot confirm as gone is treated
        as still working, so no second link is made by mistake."""
        return self.remote_state(record) in ("available", None)

    def owner_of(self, plan_id):
        """The recorded owner of a plan's share, or None (no record)."""
        try:
            record = self._load(plan_id)
        except ValueError:
            return None
        owner = record.get("owner") if isinstance(record, dict) else None
        return owner if isinstance(owner, str) else None

    def begin_access(self, plan_id, owner, connection, target, panel, still_available=None):
        """The key for an owner's "Set up panel access" run: a first share
        for the plan, or a new generation of a failed or expired one."""
        if self._load(plan_id) is None:
            public = self.prepare(plan_id, owner, connection, target, panel)
            if public is None:
                raise ValueError("The password link could not be prepared; try again.")
            return public
        return self.renew(plan_id, owner, connection, still_available)

    def for_owner(self, plan_id, user):
        """The record for its recorded owner only (offline), else None."""

        try:
            record = self._load(plan_id)
        except ValueError:
            return None
        if record is None or user is None or record.get("owner") != user:
            return None
        return record

