"""aaPanel access (docs/design/aapanel-vendor-interface.md): the gated
stdin setter in aapanel_configure_access, its read-back, and secret absence.

The vendor's bt CLI is a fixture that models the observed interface: each
operation reads one stdin line; bt 5 prints the new password in plain text;
a refusal can exit 0. Fixtures do not establish installed-version
compatibility: the shipped list of verified builds is empty.
"""

import hashlib
import json
import shlex
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bridge.webui import app as webui_app
from tests.backend.test_components import load
from tests.backend.test_journal_rollback import PLAN_A
from tests.backend.test_panels import PanelServer

FAKE_BT = r"""#!/bin/bash
printf '%s\n' "$0" "$@" >> "$MOCK_STATE/bt_argv.txt"
env > "$MOCK_STATE/bt_env_$1.txt"
[[ -t 0 ]] && echo tty >> "$MOCK_STATE/bt_tty.txt"
IFS= read -r line || line=""
mode="$(cat "$MOCK_STATE/bt_mode" 2>/dev/null)"
panel="$DSSA_ROOT/www/server/panel"
mkdir -p "$panel/data"
[[ "$mode" == fail ]] && exit 3
case "$1" in
  5) printf '%s\n' "$line" >> "$MOCK_STATE/bt_password_received"
     echo "Password changed successfully. New password: $line"
     echo "debug: password=$line" >&2 ;;
  6) printf '%s\n' "$line" > "$MOCK_STATE/bt_user" ;;
  28) if [[ "$mode" == refuse ]]; then echo "Error: the entrance is invalid"; exit 0; fi
      if [[ "$mode" == junk ]]; then line="$line extra"; fi
      printf '%s\n' "$line" > "$panel/data/admin_path.pl" ;;
  8) if [[ "$mode" == mismatch ]]; then line=8888; fi
     if [[ "$mode" == multiline ]]; then printf '80\n83\n' > "$panel/data/port.pl"
     else printf '%s\n' "$line" > "$panel/data/port.pl"; fi ;;
esac
exit 0
"""

TOOLS_PY = "# stand-in for /www/server/panel/tools.py\n"

INSTALLER = ("#!/bin/bash\n"
             'echo "password: S3cretFromVendor"\n'
             'mkdir -p "$DSSA_ROOT/www/server/panel"\n'
             f'printf %s {shlex.quote(TOOLS_PY)} > "$DSSA_ROOT/www/server/panel/tools.py"\n'
             "exit 0\n")


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


class AapanelAccessTests(PanelServer):

    def setUp(self):
        super().setUp()
        (self.tools / "bt").write_text(FAKE_BT)
        (self.tools / "bt").chmod(0o755)
        url = next(st["url"] for v in load("aapanel")["variants"] for st in v["steps"]
                   if st["type"] == "vendor_installer")
        self.write("installers.json", {url: INSTALLER})

    def gate(self, ops="5,6,28,8"):
        return f'_aapanel_verified_builds() {{ echo "{sha(FAKE_BT)} {sha(TOOLS_PY)} {ops}"; }}'

    def run_install(self, ops="5,6,28,8", mode=None):
        if mode:
            (self.state / "bt_mode").write_text(mode)
        prelude = self.gate(ops) if ops else ""
        return self.install_definition(load("aapanel"), "apt", prelude)

    def dssa(self, name):
        return self.root / "root/.dssa" / name

    def password(self):
        return self.dssa("aapanel-password").read_text().strip()

    def record(self):
        return json.loads(self.dssa("aapanel-access.json").read_text())

    def html(self, result):
        with tempfile.TemporaryDirectory() as runs:
            (Path(runs) / PLAN_A).mkdir()
            (Path(runs) / PLAN_A / "summary.json").write_text(json.dumps({"status": "done", "results": [result]}))
            with mock.patch.object(webui_app.run, "runs_dir", return_value=Path(runs)):
                return webui_app.already_run(PLAN_A)

    def surfaces(self, run, result):
        """Every DSSA output surface plus what the vendor CLI received
        through argv and its environment."""
        installed = self.root / "var/lib/dssa/installed.json"
        access = self.dssa("aapanel-access.json")
        env = "".join(p.read_text() for p in self.state.glob("bt_env_*.txt"))
        argv = (self.state / "bt_argv.txt").read_text() if (self.state / "bt_argv.txt").exists() else ""
        return {"run log / job output": run.stdout + run.stderr, "journal": self.journal(),
                "result / summary": json.dumps(result), "install record": installed.read_text() if installed.exists() else "",
                "access record": access.read_text() if access.exists() else "", "HTML": self.html(result),
                "vendor argv": argv, "vendor environment": env}

    def assert_secret_absent(self, secret, run, result):
        self.assertGreaterEqual(len(secret), 24)
        for where, text in self.surfaces(run, result).items():
            with self.subTest(surface=where):
                self.assertNotIn(secret, text)

    # --- installer output -------------------------------------------------------

    def test_unlabeled_installer_secrets_never_reach_dssa_output(self):
        """The masking regex needs a "password" label; aaPanel's installer
        output is discarded whole, so an unlabeled login is hidden too."""
        secret, entrance = "Kq7UnlabeledVendorSecret42", "x9EntranceToken"
        script = ("#!/bin/bash\n"
                  f'echo "aaPanel Internet Address: https://203.0.113.7:7800/{entrance}"\n'
                  'echo "username: vendoradmin"\n'
                  f'echo "{secret}"\n'
                  f'echo "login with {secret}" >&2\n'
                  'mkdir -p "$DSSA_ROOT/www/server/panel"\n'
                  f'printf %s {shlex.quote(TOOLS_PY)} > "$DSSA_ROOT/www/server/panel/tools.py"\n'
                  "exit 0\n")
        url = next(st["url"] for v in load("aapanel")["variants"] for st in v["steps"]
                   if st["type"] == "vendor_installer")
        self.write("installers.json", {url: script})
        code, result, run = self.run_install(ops=None)
        self.assertEqual((code, result["outcome"]), (0, "installed"), run.stderr)
        self.assertIn("Running the aaPanel installer with its output suppressed", run.stderr)
        for leaked in (secret, entrance, "vendoradmin", "203.0.113.7"):
            for where, text in self.surfaces(run, result).items():
                with self.subTest(value=leaked, surface=where):
                    self.assertNotIn(leaked, text)

    # --- the gate -----------------------------------------------------------------

    def test_an_unverified_build_never_runs_the_setter(self):
        code, result, run = self.run_install(ops=None)
        self.assertEqual(code, 0, run.stderr)
        self.assertEqual(result["outcome"], "installed")
        self.assertIn("access setup skipped: this aaPanel build is not verified for DSSA", run.stderr)
        self.assertFalse((self.state / "bt_argv.txt").exists(), "bt was not called")
        self.assertFalse(self.dssa("aapanel-password").exists(), "no unused credential is created")
        self.assertFalse(self.dssa("aapanel-access.json").exists())

    def test_a_changed_tools_py_closes_the_gate(self):
        prelude = f'_aapanel_verified_builds() {{ echo "{sha(FAKE_BT)} {sha("other")} 5,6,28,8"; }}'
        code, result, run = self.install_definition(load("aapanel"), "apt", prelude)
        self.assertEqual((code, result["outcome"]), (0, "installed"), run.stderr)
        self.assertFalse((self.state / "bt_argv.txt").exists())

    # --- success ------------------------------------------------------------------

    def test_success_sets_every_field_over_stdin_and_keeps_the_secret_on_the_server(self):
        code, result, run = self.run_install()
        self.assertEqual((code, result["outcome"]), (0, "installed"), run.stderr)
        password = self.password()
        self.assertRegex(password, r"^[A-Za-z0-9]{24}$")
        self.assertEqual(self.dssa("aapanel-password").stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.state / "bt_password_received").read_text().split(), [password], "fed on stdin")
        self.assertFalse((self.state / "bt_tty.txt").exists(), "no PTY")
        self.assertEqual((self.state / "bt_user").read_text().strip(), "aapanel")
        argv = (self.state / "bt_argv.txt").read_text().split()
        self.assertEqual([a for a in argv if not a.endswith("/bt")], ["6", "5", "28", "8"])
        self.assertIn("generated a password, stored root-only in /root/.dssa/aapanel-password", run.stderr)
        self.assertNotIn("Password changed successfully", run.stdout + run.stderr, "vendor output discarded")
        self.assertNotIn("S3cretFromVendor", run.stdout + run.stderr)
        self.assert_secret_absent(password, run, result)
        record = self.record()
        self.assertEqual(record["verified"], {"port": True, "entrance": True, "username": False})
        self.assertFalse(record["published"], "no read-only username check is known yet")
        self.assertEqual(record["withheld"], ["username"])
        self.assertNotIn("access", record)
        self.assertEqual(self.dssa("aapanel-access.json").stat().st_mode & 0o777, 0o600)

    def test_without_the_port_operation_the_firewall_changing_setter_is_not_called(self):
        code, result, run = self.run_install(ops="5,6,28")
        self.assertEqual((code, result["outcome"]), (0, "installed"), run.stderr)
        argv = (self.state / "bt_argv.txt").read_text().split()
        self.assertNotIn("8", argv)
        self.assertEqual(self.record()["withheld"], ["port", "username"])
        self.assert_secret_absent(self.password(), run, result)

    # --- configuration failures ---------------------------------------------------

    def test_a_refusal_with_exit_0_is_a_failed_configuration(self):
        code, result, run = self.run_install(mode="refuse")
        self.assertNotEqual(code, 0)
        self.assertNotEqual(result["outcome"], "installed")
        self.assertIn("aapanel: entrance read-back is missing or malformed", run.stderr)
        self.assertNotIn("the entrance is invalid", run.stdout + run.stderr, "vendor output discarded")
        record = self.record()
        self.assertFalse(record["published"])
        self.assertIn("entrance", record["withheld"])
        self.assertTrue(self.dssa("aapanel-password").exists(), "kept: the panel may already use it")
        self.assert_secret_absent(self.password(), run, result)

    def test_a_port_read_back_mismatch_is_a_failed_configuration(self):
        code, result, run = self.run_install(mode="mismatch")
        self.assertNotEqual(code, 0)
        self.assertNotEqual(result["outcome"], "installed")
        self.assertIn("aapanel: port read-back does not show 8083", run.stderr)
        self.assertEqual(self.record()["verified"]["port"], False)
        self.assert_secret_absent(self.password(), run, result)

    def test_a_malformed_read_back_never_counts_as_a_match(self):
        for mode, field, message in (("multiline", "port", "port read-back is missing or malformed"),
                                     ("junk", "entrance", "entrance read-back is missing or malformed")):
            with self.subTest(mode=mode):
                self.reset_storage()
                (self.root / "www/server/panel/data").mkdir(parents=True, exist_ok=True)
                for leftover in (self.root / "www/server/panel/data").iterdir():
                    leftover.unlink()
                (self.state / "bt_mode").write_text(mode)
                result = self.bash(f"{self.gate()}\naapanel_configure_access")
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(f"aapanel: {message}", result.stderr)
                record = self.record()
                self.assertFalse(record["verified"][field])
                self.assertFalse(record["published"])
                self.assertNotIn("access", record)

    def test_a_stale_published_record_does_not_survive_a_failed_attempt(self):
        self.reset_storage()
        self.dssa("aapanel-access.json").write_text(json.dumps(
            {"published": True, "access": {"port": 8083, "path": "/aapanel", "username": "aapanel"}}))
        for mode in ("fail", "refuse"):
            with self.subTest(mode=mode):
                (self.state / "bt_mode").write_text(mode)
                result = self.bash(f"{self.gate()}\naapanel_configure_access")
                self.assertEqual(result.returncode, 1, result.stderr)
                if mode == "fail":
                    self.assertIn("aapanel: setting the username failed", result.stderr)
                    self.assertFalse(self.dssa("aapanel-access.json").exists(), "the stale record is gone")
                else:
                    record = self.record()
                    self.assertFalse(record["published"])
                    self.assertNotIn("access", record)

    def test_the_shipped_allowlist_is_empty_and_8083_is_not_claimed(self):
        result = self.bash("_aapanel_verified_builds")
        self.assertEqual((result.returncode, result.stdout), (0, ""))
        for variant in load("aapanel")["variants"]:
            self.assertNotIn(8083, variant["conflicts"]["tcp_ports"], "only once a build allows operation 8")

    # --- retry --------------------------------------------------------------------

    def prepare_panel(self):
        panel = self.root / "www/server/panel"
        panel.mkdir(parents=True)
        (panel / "tools.py").write_text(TOOLS_PY)

    def test_a_retry_reuses_the_stored_password_without_rotating_it(self):
        self.prepare_panel()
        first = self.bash(f"{self.gate()}\naapanel_configure_access")
        self.assertEqual(first.returncode, 0, first.stderr)
        password = self.password()
        second = self.bash(f"{self.gate()}\naapanel_configure_access")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(self.password(), password, "not rotated")
        self.assertIn("reusing the stored password", second.stderr)
        self.assertEqual((self.state / "bt_password_received").read_text().split(), [password, password])
        for run in (first, second):
            self.assertNotIn(password, run.stdout + run.stderr)

    def test_a_symlinked_password_file_is_refused(self):
        self.prepare_panel()
        (self.root / "root/.dssa").mkdir(mode=0o700)
        (self.root / "root/.dssa").chmod(0o700)
        (self.root / "elsewhere").write_text("x\n")
        self.dssa("aapanel-password").symlink_to(self.root / "elsewhere")
        result = self.bash(f"{self.gate()}\naapanel_configure_access")
        self.assertEqual(result.returncode, 1)
        self.assertIn("the stored password file is unsafe or malformed; refusing", result.stderr)
        self.assertFalse((self.state / "bt_argv.txt").exists())
        self.assertEqual((self.root / "elsewhere").read_text(), "x\n", "never followed")

    def test_unsafe_or_malformed_existing_storage_is_refused_without_rotation(self):
        good = "A" * 24 + "\n"
        cases = {"group-readable": (good, 0o644), "malformed": ("short\n", 0o600), "two lines": (good + "B" * 24 + "\n", 0o600),
                 "empty": ("", 0o600), "hard link": (good, 0o600)}
        for name, (content, mode) in cases.items():
            with self.subTest(case=name):
                self.reset_storage()
                path = self.dssa("aapanel-password")
                path.write_text(content)
                path.chmod(mode)
                if name == "hard link":
                    (self.root / "linked-copy").unlink(missing_ok=True)
                    (self.root / "linked-copy").hardlink_to(path)
                result = self.bash(f"{self.gate()}\naapanel_configure_access")
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("the stored password file is unsafe or malformed; refusing", result.stderr)
                self.assertEqual(path.read_text(), content, "not rewritten")
                self.assertFalse((self.state / "bt_argv.txt").exists(), "bt was not called")
                if content:
                    self.assertNotIn(content.strip()[:24], result.stdout + result.stderr)

    def test_an_unsafe_folder_is_refused(self):
        self.prepare_panel()
        for name in ("wide", "symlink"):
            with self.subTest(case=name):
                folder = self.root / "root/.dssa"
                if folder.is_symlink():
                    folder.unlink()
                elif folder.exists():
                    folder.rmdir()
                if name == "wide":
                    folder.mkdir(mode=0o755)
                    folder.chmod(0o755)
                else:
                    (self.root / "target-dir").mkdir(mode=0o700, exist_ok=True)
                    folder.symlink_to(self.root / "target-dir")
                result = self.bash(f"{self.gate()}\naapanel_configure_access")
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("/root/.dssa is not a private folder of this user; refusing", result.stderr)
                self.assertFalse((self.state / "bt_argv.txt").exists())
                self.assertEqual(list((self.root / "target-dir").iterdir()) if name == "symlink" else [], [])

    def reset_storage(self):
        if not (self.root / "www/server/panel/tools.py").exists():
            self.prepare_panel()
        folder = self.root / "root/.dssa"
        if folder.exists():
            for child in folder.iterdir():
                child.unlink()
        else:
            folder.mkdir(mode=0o700)
        folder.chmod(0o700)
        (self.state / "bt_argv.txt").unlink(missing_ok=True)

    # --- verify and adopt are read-only ------------------------------------------

    def test_verify_and_adopt_never_call_the_setter(self):
        self.prepare_panel()
        definition = shlex.quote(json.dumps(load("aapanel")))
        result = self.bash(f"""{self.gate()}
verify_component apt {definition} apt-vendor-installer || exit 80
begin_transaction {PLAN_A} apt '[]' || exit 90
adopt_component {PLAN_A} apt {definition} apt-vendor-installer || exit 81""")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('"outcome":"verified"', result.stdout.replace(" ", ""))
        self.assertIn('"outcome":"adopted"', result.stdout.replace(" ", ""))
        self.assertFalse((self.state / "bt_argv.txt").exists(), "bt was not called")
        self.assertFalse((self.root / "root/.dssa").exists(), "nothing written")

    # --- publication --------------------------------------------------------------

    def test_access_details_are_published_only_when_every_field_is_verified(self):
        def record(*flags):
            result = self.bash("_aapanel_access_record " + " ".join(flags))
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)

        full = record("true", "true", "true")
        self.assertTrue(full["published"])
        self.assertEqual(full["access"], {"port": 8083, "path": "/aapanel", "username": "aapanel"})
        for flags, withheld in ((("false", "true", "true"), ["port"]), (("true", "false", "true"), ["entrance"]),
                                (("true", "true", "false"), ["username"])):
            with self.subTest(flags=flags):
                partial = record(*flags)
                self.assertFalse(partial["published"])
                self.assertNotIn("access", partial)
                self.assertEqual(partial["withheld"], withheld)


if __name__ == "__main__":
    unittest.main()
