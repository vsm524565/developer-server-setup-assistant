"""CyberPanel access (2026-12-01): cyberpanel_configure_access, its
published login, the sealed password for the owner's Secret Share link and
the owner's re-share (runner_share). A stand-in panel (cyberpanel_fixture)
answers the vendor's Python and the loopback sign-in.

Covers: the missing administrator (lab plan 35577928, "Administrator
matching query does not exist.") is refused before any password is set;
the password is set with the vendor's adminPass.py --password-file, or the
same vendor functions where that flag is missing; a real sign-in must
succeed before the login is published; the password is never rotated, never
on a command line and never in any output.
"""

import base64
import json
import re
import shlex

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from tests.backend import cyberpanel_fixture as fake
from tests.backend.test_components import load
from tests.backend.test_journal_rollback import PLAN_A, ROOT
from tests.backend.test_panels import PanelServer

RUNNER = ROOT / "backend/linux/engine/runner.sh"
STORED = "Qm8kZ2pX7vT4nR1sL9cW3yHd"  # a synthetic 24-character stored password
ACCESS = {"scheme": "https", "port": 8090, "path": "/", "username": "admin"}


class CyberPanelBase(PanelServer):

    def setUp(self):
        super().setUp()
        self.fake_state = fake.install_fake_cyberpanel(self.root, self.state, self.tools)
        (self.root / "root/.dssa").mkdir(mode=0o700)
        self.dir = self.root / "root/.dssa"

    def configure_access(self, extra=""):
        return self.bash(f"DSSA_CYBERPANEL_LOGIN_DEADLINE=0\nDSSA_CYBERPANEL_LOGIN_INTERVAL=0\n{extra}\n"
                         "cyberpanel_configure_access")

    def password(self):
        return (self.dir / "cyberpanel-password").read_text().strip()

    def record(self):
        return json.loads((self.dir / "cyberpanel-access.json").read_text())

    def published(self):
        return self.bash("cyberpanel_published_access").stdout.strip()

    def assert_never_exposed(self, result, secret):
        everything = (result.stdout + result.stderr + fake.recorded(self.state, "python_argv.txt")
                      + fake.recorded(self.state, "curl_argv.txt") + json.dumps(self.record()))
        self.assertNotIn(secret, everything)


class ConfigureAccessTests(CyberPanelBase):

    def test_a_missing_administrator_is_refused_before_any_password_is_set(self):
        for admins in ("0", "2"):  # no administrator at all, or none named admin
            with self.subTest(admins=admins):
                fake.switch(self.state, "admins", admins)
                fake.switch(self.state, "admin", "0")
                result = self.configure_access()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("no administrator account 'admin'", result.stderr)
                self.assertIn("no password was set", result.stderr)
                self.assertFalse((self.dir / "cyberpanel-password").exists(), "nothing generated")
                self.assertEqual(fake.recorded(self.state, "admin_password"), "", "no reset attempted")
                self.assertEqual(self.record()["withheld"], ["administrator", "login"])
                self.assertEqual(self.published(), "")

    def test_an_unreadable_database_withholds_access(self):
        fake.switch(self.state, "db_broken")
        result = self.configure_access()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("could not be read with its own tools", result.stderr)
        self.assertEqual(self.published(), "")

    def test_the_password_is_set_with_password_file_and_the_sign_in_is_verified(self):
        result = self.configure_access()
        self.assertEqual(result.returncode, 0, result.stderr)
        password = self.password()
        self.assertRegex(password, r"^[A-Za-z0-9]{24}$")
        self.assertEqual((self.dir / "cyberpanel-password").stat().st_mode & 0o777, 0o600)
        self.assertEqual(fake.recorded(self.state, "admin_password"), password)
        argv = fake.recorded(self.state, "python_argv.txt")
        self.assertRegex(argv, r"plogical/adminPass\.py --password-file \S+/root/\.dssa/cyberpanel-password")
        self.assertIn("/verifyLogin", fake.recorded(self.state, "curl_argv.txt"))
        self.assertEqual(self.record()["published"], True)
        self.assertEqual(self.record()["verified"], {"administrator": True, "login": True, "password": True})
        self.assertEqual(json.loads(self.published()), ACCESS)
        self.assert_never_exposed(result, password)
        self.assertEqual([p.name for p in self.dir.iterdir() if p.name.startswith(".")], [],
                         "no cookie jar or response left behind")

    def test_a_panel_without_password_file_uses_the_vendor_functions_from_the_file(self):
        fake.install_fake_cyberpanel(self.root, self.state, self.tools, password_file_flag=False)
        result = self.configure_access()
        self.assertEqual(result.returncode, 0, result.stderr)
        argv = fake.recorded(self.state, "python_argv.txt")
        self.assertNotIn("--password-file", argv)
        self.assertRegex(argv, r"(?m)^- \S+/root/\.dssa/cyberpanel-password$")
        self.assertEqual(fake.recorded(self.state, "admin_password"), self.password())
        self.assert_never_exposed(result, self.password())

    def test_a_stored_password_is_reused_never_rotated(self):
        stored = self.dir / "cyberpanel-password"
        stored.write_text(STORED + "\n")
        stored.chmod(0o600)
        result = self.configure_access()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(stored.read_text(), STORED + "\n")
        self.assertEqual(fake.recorded(self.state, "admin_password"), STORED)
        self.assertIn("reusing the stored password", result.stderr)

    def test_an_unsafe_stored_password_file_is_refused_not_replaced(self):
        stored = self.dir / "cyberpanel-password"
        stored.write_text(STORED + "\n")
        stored.chmod(0o644)
        result = self.configure_access()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unsafe or malformed", result.stderr)
        self.assertEqual(stored.read_text(), STORED + "\n")
        self.assertEqual(fake.recorded(self.state, "admin_password"), "")

    def test_a_failed_sign_in_withholds_the_login(self):
        for switch in ("login_fails", "no_csrf"):
            with self.subTest(switch=switch):
                fake.switch(self.state, switch)
                result = self.configure_access()
                fake.unswitch(self.state, switch)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("did not succeed", result.stderr)
                self.assertEqual(self.record()["published"], False)
                self.assertEqual(self.record()["withheld"], ["login"])
                self.assertEqual(self.published(), "")

    def test_a_failed_password_set_withholds_the_login(self):
        fake.switch(self.state, "setpass_fails")
        result = self.configure_access()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("adminPass tool failed", result.stderr)
        self.assertEqual(self.published(), "")

    def test_only_an_exact_published_record_is_copied(self):
        self.assertEqual(self.configure_access().returncode, 0)
        good = self.record()
        for change in ({"port": 8443}, {"username": "root"}, {"scheme": "http"}, {"path": "/x"}):
            with self.subTest(change=change):
                (self.dir / "cyberpanel-access.json").write_text(json.dumps({**good, "access": {**ACCESS, **change}}))
                self.assertEqual(self.published(), "")
        (self.dir / "cyberpanel-access.json").write_text(json.dumps({**good, "verified": {**good["verified"], "login": False}}))
        self.assertEqual(self.published(), "")


class SealAndShareTests(CyberPanelBase):

    def setUp(self):
        super().setUp()
        stored = self.dir / "cyberpanel-password"
        stored.write_text(STORED + "\n")
        stored.chmod(0o600)
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        self.pub = self.key.public_key().public_bytes(serialization.Encoding.PEM,
                                                      serialization.PublicFormat.SubjectPublicKeyInfo).decode()

    def open(self, blob):
        return self.key.decrypt(blob, padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(),
                                                   label=None)).decode()

    def summary(self, results):
        state = self.root / "var/lib/dssa"
        for folder, mode in ((state, 0o711), (state / "runs", 0o700), (state / "runs" / PLAN_A, 0o700)):
            folder.mkdir(parents=True, exist_ok=True)
            folder.chmod(mode)  # the engine refuses a state folder others can write
        (state / "runs" / PLAN_A / "summary.json").write_text(json.dumps({"status": "completed", "results": results}))

    def share(self, pub=None):
        stubs = "dssa_require_commands() { return 0; }\n"
        return self.bash(f"source {shlex.quote(str(RUNNER))}\n{stubs}"
                         f"runner_share {PLAN_A} {shlex.quote(self.pub if pub is None else pub)}")

    def private(self, stdout):
        files = dict(re.findall(r"(?m)^DSSA_FILE (\S+) (\S+)$", stdout))
        return {name: base64.b64decode(data) for name, data in files.items()}

    def test_the_stored_password_is_sealed_for_the_owner(self):
        out = self.state / "env.enc"
        result = self.bash(f"cyberpanel_seal_password {shlex.quote(self.pub)} {shlex.quote(str(out))}")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.open(out.read_bytes()), STORED)
        self.assertNotIn(STORED, result.stdout + result.stderr)

    def test_runner_share_seals_the_same_password_again_without_rotation(self):
        self.summary([{"component": "cyberpanel", "outcome": "installed", "access": ACCESS}])
        result = self.share()
        self.assertEqual(result.returncode, 0, result.stderr)
        files = self.private(result.stdout)
        self.assertEqual(list(files), ["panel-secret.enc"])
        self.assertEqual(self.open(files["panel-secret.enc"]), STORED)
        self.assertEqual((self.dir / "cyberpanel-password").read_text(), STORED + "\n", "never rotated")
        self.assertNotIn(STORED, result.stdout + result.stderr)
        self.assertIn("DSSA_EXIT 0", result.stdout)
        self.assertFalse((self.root / "var/lib/dssa/envelopes" / f"{PLAN_A}.enc").exists(), "delivered once")

    def test_runner_share_refuses_without_a_published_login_or_key(self):
        for results, pub, message in (
                (None, None, "no finished run"),
                ([{"component": "cyberpanel", "outcome": "installed"}], None, "no verified panel login"),
                ([{"component": "cyberpanel", "outcome": "failed", "access": ACCESS}], None, "no verified panel login"),
                ([{"component": "cyberpanel", "outcome": "installed", "access": ACCESS}], "", "No Secret Share key")):
            with self.subTest(message=message, results=results):
                run = self.root / "var/lib/dssa/runs" / PLAN_A
                if run.exists():
                    (run / "summary.json").unlink(missing_ok=True)
                    run.rmdir()
                if results is not None:
                    self.summary(results)
                result = self.share(pub)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)
                self.assertEqual(self.private(result.stdout), {})

    def test_an_aapanel_run_seals_the_aapanel_password(self):
        (self.dir / "aapanel-password").write_text("Zz9Yy8Xx7Ww6Vv5Uu4Tt3Ss2\n")
        (self.dir / "aapanel-password").chmod(0o600)
        self.summary([{"component": "aapanel", "outcome": "installed", "access": {"scheme": "https"}}])
        files = self.private(self.share().stdout)
        self.assertEqual(self.open(files["panel-secret.enc"]), "Zz9Yy8Xx7Ww6Vv5Uu4Tt3Ss2")


class InstallTests(CyberPanelBase):

    def test_the_cyberpanel_install_publishes_only_after_the_sign_in(self):
        self.serve("cyberpanel")
        code, result, run = self.install_definition(load("cyberpanel"),
                                                    prelude="DSSA_CYBERPANEL_LOGIN_DEADLINE=0")
        self.assertEqual(code, 0, run.stderr)
        self.assertEqual(result["outcome"], "installed")
        self.assertEqual(json.loads(self.published()), ACCESS)
        output = run.stdout + run.stderr + self.journal()
        self.assertNotIn(self.password(), output)
        self.assertIn("signed in as admin on loopback", run.stderr)

    def test_an_install_without_an_administrator_is_not_reported_as_ready(self):
        self.serve("cyberpanel")
        fake.switch(self.state, "admin", "0")
        code, result, run = self.install_definition(load("cyberpanel"),
                                                    prelude="DSSA_CYBERPANEL_LOGIN_DEADLINE=0")
        self.assertNotEqual(result["outcome"], "installed")
        self.assertIn("no administrator account 'admin'", run.stderr)
        self.assertEqual(self.published(), "")
