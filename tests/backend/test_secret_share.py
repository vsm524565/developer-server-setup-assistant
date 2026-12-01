"""Owner-only Secret Share links for aaPanel (bridge/webui/secret_share.py).

A local HTTPS fixture follows Secret Share's /api/create and /api/redeem
contract (server.mjs). No live service is contacted.
"""

import base64
import datetime
import ipaddress
import json
import os
import re
import shlex
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.x509.oid import NameOID

from bridge.components import run
from bridge.webui import secret_share
from bridge.webui.secret_share import ShareStore
from tests.backend.test_journal_rollback import PLAN_A
from tests.backend.test_panels import PanelServer

ROOT = Path(__file__).resolve().parents[2]
RUNNER = ROOT / "backend/linux/engine/runner.sh"
SECRET_SHARE = Path(os.environ.get("DSSA_SECRET_SHARE_DIR", "/home/vivek/projects/secret-share"))
PASSWORD = "Abcdefghijklmnopqrstuvwx"  # the 24-character shape DSSA generates
TOKEN = re.compile(r"^[A-Za-z0-9_-]{43}$")


def certificate(folder):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
            .sign(key, hashes.SHA256()))
    (folder / "cert.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (folder / "key.pem").write_bytes(key.private_bytes(serialization.Encoding.PEM,
                                                       serialization.PrivateFormat.PKCS8,
                                                       serialization.NoEncryption()))
    return folder / "cert.pem", folder / "key.pem"


class Fixture:
    """Secret Share's create/redeem contract over HTTPS (in memory)."""

    def __init__(self, folder, delay=None):
        cert, key = certificate(folder)
        self.cert = cert
        self.expires = None  # None: now + the requested ttl
        self.secrets, self.creates, self.landings, self.statuses = {}, [], [], []
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def send(self, status, body):
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def landing(self):
                """Where a redirect points: answers like a successful create."""
                fixture.landings.append(self.command)
                token = base64.urlsafe_b64encode(os.urandom(32)).rstrip(b"=").decode()
                return self.send(201, {"id": token, "revokeToken": token,
                                       "expiresAt": int(time.time() * 1000) + 86_400_000})

            def do_GET(self):
                if self.path == "/landing":
                    return self.landing()
                return self.send(404, {"error": "Not found."})

            def do_POST(self):
                if delay:
                    delay.wait(5)
                moved = re.fullmatch(r"/moved/(30[12378])/api/create", self.path)
                if moved:  # any redirect, as a hijacked or misconfigured host would send
                    self.send_response(int(moved.group(1)))
                    self.send_header("Location", fixture.url + "/landing")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return None
                if self.path == "/landing":
                    return self.landing()
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.headers["Content-Type"] != "application/json":
                    return self.send(415, {"error": "Expected same-origin JSON."})
                if self.path == "/api/create":
                    ok = (body.get("ttl") in (300, 3600, 86400, 604800) and isinstance(body.get("ciphertext"), str)
                          and 39 <= len(body["ciphertext"]) <= 11000
                          and re.fullmatch(r"[A-Za-z0-9_-]+", body["ciphertext"])
                          and type(body.get("revealLimit", 1)) is int and 1 <= body.get("revealLimit", 1) <= 100)
                    if not ok:
                        return self.send(400, {"error": "Invalid encrypted payload or expiry."})
                    fixture.creates.append(body)
                    token = base64.urlsafe_b64encode(os.urandom(32)).rstrip(b"=").decode()
                    fixture.secrets[token] = dict(body)
                    revoke = base64.urlsafe_b64encode(os.urandom(32)).rstrip(b"=").decode()
                    expires = (int(time.time() * 1000) + body["ttl"] * 1000 if fixture.expires is None
                               else fixture.expires)
                    return self.send(201, {"id": token, "revokeToken": revoke, "expiresAt": expires})
                if self.path == "/api/status":
                    fixture.statuses.append(body)
                    entry = fixture.secrets.get(body.get("id"))
                    if not entry:
                        return self.send(200, {"state": "missing"})
                    return self.send(200, {"state": "available" if entry["revealLimit"] > 0 else "redeemed"})
                if self.path == "/api/redeem":
                    entry = fixture.secrets.get(body.get("id"))
                    if not entry or entry["revealLimit"] < 1:
                        return self.send(200, {"state": "missing"})
                    entry["revealLimit"] -= 1
                    return self.send(200, {"ciphertext": entry["ciphertext"]})
                return self.send(404, {"error": "Not found."})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        self.url = f"https://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def redeem(self, link):
        token = link.split("#v1.", 1)[1].split(".")[0]
        entry = self.secrets.get(token)
        return entry["ciphertext"] if entry else None


def open_v1(ciphertext, material):
    """Python mirror of public/crypto.mjs decode + decryptSecret."""
    def decode(value):
        data = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
        assert base64.urlsafe_b64encode(data).rstrip(b"=").decode() == value, "canonical"
        return data
    data, key = decode(ciphertext), decode(material)
    assert len(key) == 32
    return AESGCM(key).decrypt(data[:12], data[12:], b"secret-share:v1:secret").decode("utf-8")


class StoreBase(unittest.TestCase):

    def setUp(self):
        self.share_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.share_tmp.cleanup)
        self.share_home = Path(self.share_tmp.name)
        self.fixture = Fixture(self.share_home)
        self.addCleanup(self.fixture.close)
        self.store = self.make_store()

    def make_store(self, url=None, context="trusted", timeout=5):
        if context == "trusted":
            context = ssl.create_default_context(cafile=str(self.fixture.cert))
        return ShareStore(self.share_home / "secret-shares", service=url or self.fixture.url,
                          context=context, timeout=timeout)

    def sealed(self, public, password=PASSWORD):
        """What the target returns: the password sealed by openssl (as the hook)."""
        key = serialization.load_pem_public_key(public.read_bytes())
        from cryptography.hazmat.primitives.asymmetric import padding
        return key.encrypt(password.encode() + b"\n", padding.OAEP(
            mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None))

    def record(self, store=None):
        return json.loads(((store or self.store).root / PLAN_A / "record.json").read_text())


class ShareStoreTests(StoreBase):

    def test_a_link_round_trips_through_the_v1_format(self):
        public = self.store.prepare(PLAN_A, "alice", "dssa-temp-" + "c" * 16, "tmp1")
        self.assertEqual(self.store.complete(PLAN_A, self.sealed(public)), "ready")
        record = self.record()
        link = record["link"]
        self.assertRegex(link, r"^" + re.escape(self.fixture.url) + r"/#v1\.[A-Za-z0-9_-]{43}\.[A-Za-z0-9_-]{43}$")
        self.assertEqual(self.fixture.creates[0]["ttl"], 86400)
        self.assertEqual(self.fixture.creates[0]["revealLimit"], 10)
        material = link.rsplit(".", 1)[1]
        self.assertEqual(open_v1(self.fixture.redeem(link), material), PASSWORD)
        self.assertNotIn(PASSWORD, json.dumps(self.fixture.creates), "only ciphertext is sent")
        self.assertNotIn(material, json.dumps(self.fixture.creates), "the key stays in the link fragment")
        folder = self.store.root / PLAN_A
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["record.json"], "one-use key deleted")
        for path in (self.store.root, folder, folder / "record.json"):
            self.assertEqual(path.stat().st_mode & 0o077, 0, path)
        self.assertEqual((record["owner"], record["plan_id"]), ("alice", PLAN_A))

    @unittest.skipUnless(shutil.which("node") and (SECRET_SHARE / "public/crypto.mjs").is_file(),
                         "needs node and the Secret Share checkout")
    def test_the_link_decrypts_with_secret_shares_own_browser_code(self):
        public = self.store.prepare(PLAN_A, "alice", "c", "tmp1")
        self.store.complete(PLAN_A, self.sealed(public))
        link = self.record()["link"]
        script = ("import {parseMaterial, unlockMaterial, decryptSecret} from "
                  + json.dumps((SECRET_SHARE / "public/crypto.mjs").as_uri()) + ";\n"
                  "let input = ''; for await (const c of process.stdin) input += c;\n"
                  "const {link, ciphertext} = JSON.parse(input);\n"
                  "const [, version, id, material] = new URL(link).hash.match(/^#(v1)\\.([^.]+)\\.(.+)$/);\n"
                  "const key = await unlockMaterial(parseMaterial(material), '');\n"
                  "process.stdout.write(await decryptSecret(ciphertext, key));\n")
        result = subprocess.run(["node", "--input-type=module", "-e", script], text=True, capture_output=True,
                                input=json.dumps({"link": link, "ciphertext": self.fixture.redeem(link)}),
                                timeout=60, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, PASSWORD)

    def test_retry_and_refresh_never_mint_a_second_share(self):
        public = self.store.prepare(PLAN_A, "alice", "c", "tmp1")
        blob = self.sealed(public)
        self.assertEqual(self.store.complete(PLAN_A, blob), "ready")
        link = self.record()["link"]
        self.assertEqual(self.store.complete(PLAN_A, blob), "ready")
        self.assertIsNone(self.store.prepare(PLAN_A, "alice", "c", "tmp1"), "no new key for a used plan")
        self.assertEqual(len(self.fixture.creates), 1)
        self.assertEqual(self.record()["link"], link)

    def test_an_interrupted_attempt_is_not_retried(self):
        public = self.store.prepare(PLAN_A, "alice", "c", "tmp1")
        record = self.record()
        record["state"] = "creating"
        (self.store.root / PLAN_A / "record.json").write_text(json.dumps(record))
        self.assertEqual(self.store.complete(PLAN_A, self.sealed(public)), "failed")
        self.assertEqual((self.record()["state"], self.record()["reason"]), ("failed", "interrupted"))
        self.assertEqual(self.fixture.creates, [])

    def test_prepare_reuses_its_pending_key_and_refuses_another_owner(self):
        first = self.store.prepare(PLAN_A, "alice", "c", "tmp1")
        self.assertEqual(self.store.prepare(PLAN_A, "alice", "c", "tmp1"), first)
        self.assertIsNone(self.store.prepare(PLAN_A, "bob", "b", "tmp1"))

    def test_an_untrusted_certificate_fails_closed(self):
        store = self.make_store(context=None)  # the system default does not trust the fixture
        public = store.prepare(PLAN_A, "alice", "c", "tmp1")
        self.assertEqual(store.complete(PLAN_A, self.sealed(public)), "failed")
        self.assertEqual(self.record(store)["reason"], "tls")
        self.assertNotIn("link", self.record(store))
        self.assertEqual(self.fixture.creates, [])
        self.assertFalse((store.root / PLAN_A / "key.pem").exists(), "the key is deleted on failure too")

    def test_plain_http_is_refused(self):
        store = self.make_store(url=self.fixture.url.replace("https", "http"))
        public = store.prepare(PLAN_A, "alice", "c", "tmp1")
        self.assertEqual(store.complete(PLAN_A, self.sealed(public)), "failed")
        self.assertEqual(self.record(store)["reason"], "tls")

    def test_a_silent_service_times_out(self):
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        self.addCleanup(listener.close)
        store = self.make_store(url=f"https://127.0.0.1:{listener.getsockname()[1]}", timeout=0.5)
        public = store.prepare(PLAN_A, "alice", "c", "tmp1")
        self.assertEqual(store.complete(PLAN_A, self.sealed(public)), "failed")
        self.assertEqual(self.record(store)["reason"], "timeout")

    def test_a_refusal_or_bad_answer_fails_without_a_link(self):
        public = self.store.prepare(PLAN_A, "alice", "c", "tmp1")
        self.store.service = self.fixture.url + "/nothing"
        self.assertEqual(self.store.complete(PLAN_A, self.sealed(public)), "failed")
        self.assertEqual(self.record()["reason"], "refused")

    def test_a_redirect_is_refused_and_never_followed(self):
        for code in (301, 302, 303, 307, 308):
            with self.subTest(code=code):
                shutil.rmtree(self.store.root / PLAN_A, ignore_errors=True)
                public = self.store.prepare(PLAN_A, "alice", "c", "tmp1")
                self.store.service = f"{self.fixture.url}/moved/{code}"
                self.assertEqual(self.store.complete(PLAN_A, self.sealed(public)), "failed")
                self.assertEqual(self.record()["reason"], "refused")
                self.assertNotIn("link", self.record())
                self.assertEqual(self.fixture.landings, [], "the redirect target is never contacted")
                self.assertFalse((self.store.root / PLAN_A / "key.pem").exists())

    def test_a_failed_preparation_leaves_nothing_behind(self):
        folder = self.store.root / PLAN_A
        original = ShareStore._write_new

        def disk_full_at(name):
            def write(path, data):
                if Path(path).name == name:
                    raise OSError(28, "No space left on device")
                return original(path, data)
            return write

        for name in ("key.pem", "public.pem", "record.json"):
            with self.subTest(failing=name), mock.patch.object(ShareStore, "_write_new",
                                                               staticmethod(disk_full_at(name))):
                with self.assertRaises(OSError):
                    self.store.prepare(PLAN_A, "alice", "c", "tmp1")
                self.assertFalse(folder.exists(), "the attempt's key, public key and folder are removed")
        with mock.patch.object(secret_share.rsa, "generate_private_key", side_effect=RuntimeError("no entropy")):
            with self.assertRaises(RuntimeError):
                self.store.prepare(PLAN_A, "alice", "c", "tmp1")
        self.assertFalse(folder.exists())
        public = self.store.prepare(PLAN_A, "alice", "c", "tmp1")
        self.assertIsNotNone(public, "a later attempt is not locked out")
        self.assertEqual(self.store.complete(PLAN_A, self.sealed(public)), "ready")

    def test_a_failed_preparation_keeps_an_existing_attempt(self):
        folder = self.store.root / PLAN_A
        folder.mkdir(parents=True)
        (folder / "key.pem").write_bytes(b"another attempt's key")
        with self.assertRaises(FileExistsError):
            self.store.prepare(PLAN_A, "alice", "c", "tmp1")
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["key.pem"])
        self.assertEqual((folder / "key.pem").read_bytes(), b"another attempt's key")

        shutil.rmtree(folder)
        public = self.store.prepare(PLAN_A, "alice", "c", "tmp1")
        before = {p.name: p.read_bytes() for p in folder.iterdir()}
        with mock.patch.object(ShareStore, "_write_new", side_effect=OSError(28, "No space left")):
            self.assertEqual(self.store.prepare(PLAN_A, "alice", "c", "tmp1"), public, "reused, not rewritten")
            self.assertIsNone(self.store.prepare(PLAN_A, "bob", "b", "tmp1"))
        self.assertEqual({p.name: p.read_bytes() for p in folder.iterdir()}, before)

    def test_a_partly_written_file_is_removed(self):
        path = self.share_home / "partial"
        with self.assertRaises(TypeError):
            ShareStore._write_new(path, None)  # the file opens, then the write fails
        self.assertFalse(path.exists())
        path.write_bytes(b"kept")
        with self.assertRaises(FileExistsError):
            ShareStore._write_new(path, b"new")
        self.assertEqual(path.read_bytes(), b"kept", "an existing file is never replaced or removed")

    def test_a_tampered_blob_fails_without_posting(self):
        self.store.prepare(PLAN_A, "alice", "c", "tmp1")
        self.assertEqual(self.store.complete(PLAN_A, b"\x00" * 384), "failed")
        self.assertEqual(self.record()["reason"], "decrypt")
        self.assertEqual(self.fixture.creates, [])

    def test_a_missing_delivery_retires_the_pending_key(self):
        public = self.store.prepare(PLAN_A, "alice", "c", "tmp1")
        blob = self.sealed(public)
        self.assertEqual(self.store.retire(PLAN_A), "failed")
        folder = self.store.root / PLAN_A
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["record.json"])
        self.assertEqual(self.record()["reason"], "not_delivered")
        self.assertEqual(self.store.complete(PLAN_A, blob), "failed", "a late envelope cannot be opened")
        self.assertEqual(self.fixture.creates, [])
        self.assertIsNone(self.store.prepare(PLAN_A, "alice", "c", "tmp1"), "no second key either")
        self.assertIsNone(self.store.retire("22222222-2222-4222-8222-222222222222"), "no record: nothing")

    def test_retiring_a_finished_share_changes_nothing(self):
        public = self.store.prepare(PLAN_A, "alice", "c", "tmp1")
        self.store.complete(PLAN_A, self.sealed(public))
        self.assertEqual(self.store.retire(PLAN_A), "ready")
        self.assertEqual(self.record()["state"], "ready")

    def test_a_malformed_expiry_is_refused(self):
        now = int(time.time() * 1000)
        for value in ("1900000000000", True, 1.9e12, [], -1, 0, 10 ** 20, now - 3_600_000,
                      now + 30 * 86_400_000):
            with self.subTest(expires=value):
                folder = self.store.root / PLAN_A
                shutil.rmtree(folder, ignore_errors=True)
                self.fixture.expires = value
                public = self.store.prepare(PLAN_A, "alice", "c", "tmp1")
                self.assertEqual(self.store.complete(PLAN_A, self.sealed(public)), "failed")
                self.assertEqual(self.record()["reason"], "invalid")
                self.assertNotIn("link", self.record())

    def test_only_the_recorded_owner_reads_the_record(self):
        public = self.store.prepare(PLAN_A, "alice", "c", "tmp1")
        self.store.complete(PLAN_A, self.sealed(public))
        self.assertEqual(self.store.for_owner(PLAN_A, "alice")["state"], "ready")
        for user in ("bob", None, ""):
            self.assertIsNone(self.store.for_owner(PLAN_A, user))
        self.assertIsNone(self.store.for_owner("../" + PLAN_A, "alice"))


class MarkerTests(unittest.TestCase):

    def test_the_sealed_password_is_kept_private_never_saved_or_shown(self):
        out = __import__("io").BytesIO()
        marker = run.MarkerFilter(out)
        blob = b"\x01" * 384
        marker.feed(b"hello\nDSSA_FILE panel-secret.enc " + base64.b64encode(blob) + b"\n"
                    b"DSSA_FILE summary.json " + base64.b64encode(b"{}") + b"\nDSSA_EXIT 0\n")
        marker.close()
        self.assertEqual(out.getvalue(), b"hello\n")
        self.assertEqual(marker.private, {"panel-secret.enc": blob})
        self.assertNotIn("panel-secret.enc", marker.files)
        with tempfile.TemporaryDirectory() as state:
            outcome = run._finish(0, marker, PLAN_A, Path(state))
            saved = sorted(p.name for p in Path(outcome.directory).iterdir())
        self.assertEqual(saved, ["summary.json"])
        self.assertEqual(outcome.private, {"panel-secret.enc": blob})


class TargetSealTests(PanelServer, StoreBase):
    """The hook and runner on the (fake) server, then the store here."""

    def setUp(self):
        PanelServer.setUp(self)
        StoreBase.setUp(self)
        folder = self.root / "root/.dssa"
        folder.mkdir(parents=True, mode=0o700)
        secret = folder / "aapanel-password"
        secret.write_text(PASSWORD + "\n")
        secret.chmod(0o600)

    def envelope(self):
        return self.root / "var/lib/dssa/envelopes" / f"{PLAN_A}.enc"

    def run_dir(self):
        return self.root / "var/lib/dssa/runs" / PLAN_A

    def runner(self, public, summary, extra=""):
        pub = public.read_text().strip() if public else ""
        body = f"""source {shlex.quote(str(RUNNER))}
DSSA_SHARE_PUBKEY={shlex.quote(pub)}
apply_plan() {{ printf '%s\\n' {shlex.quote(json.dumps(summary))}; return 0; }}
{extra}
mkdir -p "$(_runner_dir {PLAN_A})"
runner_run '{{"plan_id": "{PLAN_A}"}}' '[]' || exit 70
_runner_emit_all {PLAN_A}"""
        return self.bash(body)

    def tool(self, name, script):
        path = self.tools / name
        path.unlink(missing_ok=True)
        path.write_text("#!/usr/bin/env bash\n" + script)
        path.chmod(0o755)

    def installed(self):
        return {"status": "completed", "results": [{"component": "aapanel", "outcome": "installed",
                                                    "access": {"scheme": "https", "port": 19025}}]}

    def private(self, stdout):
        marker = run.MarkerFilter(__import__("io").BytesIO())
        marker.feed(stdout.encode())
        marker.close()
        return marker.private

    def test_the_server_seals_the_password_outside_the_run_folder(self):
        public = self.store.prepare(PLAN_A, "alice", "c", "tmp1")
        result = self.runner(public, self.installed())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.private(result.stdout), {}, "the run files never carry it")
        self.assertNotIn("aapanel", " ".join(p.name for p in self.run_dir().iterdir()))
        blob = self.envelope().read_bytes()
        self.assertEqual(len(blob), 384)
        self.assertEqual(self.envelope().stat().st_mode & 0o077, 0)
        self.assertEqual(self.envelope().parent.stat().st_mode & 0o077, 0)
        self.assertEqual(self.store.complete(PLAN_A, blob), "ready")
        link = self.record()["link"]
        self.assertEqual(open_v1(self.fixture.redeem(link), link.rsplit(".", 1)[1]), PASSWORD)
        self.assertNotIn(PASSWORD, result.stdout + result.stderr)
        self.assertEqual([p.name for p in self.envelope().parent.iterdir()], [f"{PLAN_A}.enc"],
                         "no key or temporary file left behind")

    def test_the_initial_apply_delivers_it_once_and_report_and_resume_never(self):
        bundle = self.state / "bundle.sh"
        bundle.write_text(f"""set -u
mkdir -p -m 700 "$DSSA_ROOT/var/lib/dssa/envelopes"
printf 'sealed-bytes' > "$DSSA_ROOT/var/lib/dssa/envelopes/{PLAN_A}.enc"
echo '{{"status": "completed", "results": []}}' > "$DSSA_ROOT/var/lib/dssa/runs/{PLAN_A}/summary.json"
""")
        stubs = "dssa_require_commands() { return 0; }\n"
        start = self.bash(f"source {shlex.quote(str(RUNNER))}\n{stubs}"
                          f"runner_start {PLAN_A} {shlex.quote(str(bundle))} '{{}}' '[]'")
        self.assertEqual(start.returncode, 0, start.stderr)
        self.assertEqual(self.private(start.stdout), {"panel-secret.enc": b"sealed-bytes"})
        self.assertFalse(self.envelope().exists(), "removed once delivered")
        # A later Report or Resume returns no envelope, even if one reappeared.
        self.envelope().write_bytes(b"late")
        report = self.bash(f"source {shlex.quote(str(RUNNER))}\n{stubs}runner_report {PLAN_A}")
        resume = self.bash(f"source {shlex.quote(str(RUNNER))}\n{stubs}"
                           f"resume_rollback() {{ echo '{{\"results\": []}}'; }}\nrunner_resume {PLAN_A} apt")
        for result in (report, resume):
            with self.subTest(stdout=result.stdout[:30]):
                self.assertNotIn("panel-secret.enc", result.stdout)
                self.assertEqual(self.private(result.stdout), {})

    def test_an_undelivered_envelope_expires_after_a_day(self):
        self.envelope().parent.mkdir(parents=True, mode=0o700)
        self.envelope().write_bytes(b"old")
        os.utime(self.envelope(), (time.time() - 2 * 86400,) * 2)
        fresh = self.envelope().parent / "22222222-2222-4222-8222-222222222222.enc"
        fresh.write_bytes(b"new")
        result = self.bash(f"source {shlex.quote(str(RUNNER))}\n_runner_envelope_retention")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.envelope().exists())
        self.assertTrue(fresh.exists())

    def test_nothing_is_sealed_without_a_published_login_or_key(self):
        public = self.store.prepare(PLAN_A, "alice", "c", "tmp1")
        for summary, key in ((self.installed(), None),
                             ({"status": "partial", "results": [{"component": "aapanel",
                                                                 "outcome": "failed_rolled_back"}]}, public),
                             ({"status": "completed", "results": [{"component": "aapanel",
                                                                   "outcome": "installed"}]}, public)):
            with self.subTest(summary=json.dumps(summary)[:60], key=bool(key)):
                result = self.runner(key, summary)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(self.envelope().exists())

    def assert_fallback(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("could not encrypt the password for Secret Share; the root-only file stays the fallback",
                      result.stderr)
        self.assertFalse(self.envelope().exists())
        self.assertEqual([p.name for p in self.envelope().parent.iterdir()], [], "temporary files removed")
        summary = json.loads((self.run_dir() / "summary.json").read_text())
        self.assertEqual(summary["results"][0]["outcome"], "installed")
        self.assertTrue((self.root / "root/.dssa/aapanel-password").exists())

    def test_a_sealing_failure_keeps_the_install_result_and_the_fallback(self):
        public = self.store.prepare(PLAN_A, "alice", "c", "tmp1")
        self.tool("openssl", "cat > /dev/null; exit 1\n")
        self.assert_fallback(self.runner(public, self.installed()))

    def test_a_stalled_encryption_is_stopped(self):
        public = self.store.prepare(PLAN_A, "alice", "c", "tmp1")
        self.tool("openssl", "sleep 60\n")
        started = time.monotonic()
        result = self.runner(public, self.installed(), "DSSA_SHARE_SEAL_TIMEOUT=1")
        self.assertLess(time.monotonic() - started, 15, "bounded by the seal timeout")
        self.assert_fallback(result)

if __name__ == "__main__":
    unittest.main()
