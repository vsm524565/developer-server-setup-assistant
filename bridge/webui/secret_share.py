"""Owner-only Secret Share links for aaPanel's generated password.

Flow (one share per plan, never minted twice):

1. prepare(): before a temporary Apply, a one-use RSA-3072 key pair is made
   in a private, owner-scoped folder. Only the public key goes to the
   server (in the run bundle).
2. On the server, after aaPanel's login is verified, the root-only password
   file is encrypted to that public key (RSA-OAEP-SHA256) and returned as
   the private result file ``aapanel-secret.enc``. It never reaches the run
   folder, the terminal or a log on this machine.
3. complete(): the password is decrypted in memory, encrypted again in
   Secret Share's v1 format (AES-256-GCM, 12-byte IV prefix, associated data
   ``secret-share:v1:secret``, base64url), and posted over verified HTTPS.
   The private key is deleted whatever happens. The link is kept only in
   the private record, for the recorded owner.

A record is created once (exclusive create) and moves pending -> creating
-> ready | failed. A record found in "creating" (an interrupted attempt) or
in a final state is never retried, so a retry or refresh cannot mint a
duplicate. Any failure leaves the root-only password file as the fallback.
"""

import base64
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
PRIVATE_FILE = "aapanel-secret.enc"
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
}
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

    # --- private storage -----------------------------------------------------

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

    def prepare(self, plan_id, owner, connection, target):
        """The public key file for this plan's run (made once, reused)."""

        with self.lock:
            existed = self._dir(plan_id).is_dir()
            folder = self._dir(plan_id, create=True)
            record = self._load(plan_id)
            public = folder / "public.pem"
            if record is not None:
                if (record.get("state") == "pending" and record.get("owner") == owner
                        and public.is_file() and (folder / "key.pem").is_file()):
                    return public
                return None  # already used or not this owner's: no new key
            created = []  # only what this attempt made is removed on failure
            try:
                key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
                for path, data in (
                        (folder / "key.pem", key.private_bytes(
                            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption())),
                        (public, key.public_key().public_bytes(
                            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)),
                        (folder / "record.json", json.dumps(
                            {"plan_id": plan_id, "owner": owner, "connection": connection, "target": target,
                             "state": "pending", "created": int(time.time())}).encode())):
                    self._write_new(path, data)
                    created.append(path)
            except BaseException:
                for path in reversed(created):
                    path.unlink(missing_ok=True)
                if not existed:
                    try:
                        folder.rmdir()  # only if this attempt made it and it is empty
                    except OSError:
                        pass
                raise
            return public

    def complete(self, plan_id, blob):
        """Create the share from the server's encrypted password. Returns the
        final state; never posts twice for one plan."""

        with self.lock:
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
            with self.lock:
                record.update(state="ready", link=link, revoke_token=answer["revokeToken"],
                              expires_at=answer["expiresAt"], reveal_limit=REVEAL_LIMIT)
                self._replace(plan_id, record)
            return "ready"
        finally:
            for i in range(len(password)):
                password[i] = 0

    def retire(self, plan_id, reason="not_delivered"):
        """No encrypted password came back (or no run started): delete the
        pending key so a late envelope can never be opened. Final states are
        left alone. Returns the state, or None without a record."""

        with self.lock:
            record = self._load(plan_id)
            if record is None:
                return None
            if record.get("state") in FINAL:
                return record["state"]
            for name in ("key.pem", "public.pem"):
                (self._dir(plan_id) / name).unlink(missing_ok=True)
            return self._fail(plan_id, record, reason)

    def _fail(self, plan_id, record, reason):
        with self.lock:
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

    def for_owner(self, plan_id, user):
        """The record for its recorded owner only (offline), else None."""

        try:
            record = self._load(plan_id)
        except ValueError:
            return None
        if record is None or user is None or record.get("owner") != user:
            return None
        return record

