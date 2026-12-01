"""Web UI accounts (owner decisions 2026-12-01).

- Users are added, reset and removed on the command line only; the web UI
  lets a signed-in user change their own password.
- A user added or reset on the command line must choose a new password at
  first sign-in and can reach nothing else until then.
- A password change (web or command line) or removing the user ends the
  user's sessions; a web change gives the changing browser a new session.
"""

import json
import re
import stat
import tempfile
import threading
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

from bridge.webui import __main__ as cli
from bridge.webui.auth import AuthError, Sessions, Users
from tests.backend.test_webui import HttpBase

OLD = "correct horse battery"
NEW = "a brand new passphrase"


class UsersTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "users.json"
        self.users = Users(self.path)
        self.users.add("alice", OLD)
        self.now = [1000.0]
        self.sessions = Sessions(self.users, clock=lambda: self.now[0])

    def test_own_change_needs_the_current_password_and_a_new_long_one(self):
        with self.assertRaisesRegex(AuthError, "current password is wrong"):
            self.users.change_password("alice", "wrong password!!", NEW)
        with self.assertRaisesRegex(AuthError, "at least 12"):
            self.users.change_password("alice", OLD, "short")
        with self.assertRaisesRegex(AuthError, "different"):
            self.users.change_password("alice", OLD, OLD)
        self.users.change_password("alice", OLD, NEW)
        self.assertTrue(self.users.verify("alice", NEW))
        self.assertFalse(self.users.verify("alice", OLD))
        self.assertNotIn(NEW, self.path.read_text())

    def test_command_line_users_must_change_and_the_change_clears_it(self):
        self.users.add("bob", "given by the admin", must_change=True)
        self.assertTrue(self.users.state("bob")[1])
        self.assertFalse(self.users.state("alice")[1], "existing users are not forced")
        self.users.change_password("bob", "given by the admin", NEW)
        self.assertFalse(self.users.state("bob")[1])

    def test_web_change_ends_every_session_and_issues_a_new_one(self):
        first = self.sessions.login("alice", OLD)
        second = self.sessions.login("alice", OLD)
        self.users.add("carol", OLD)
        other = self.sessions.login("carol", OLD)
        fresh = self.sessions.change_password(first, OLD, NEW)
        self.assertIsNone(self.sessions.get(first))
        self.assertIsNone(self.sessions.get(second), "signed out everywhere else")
        self.assertEqual(self.sessions.get(fresh)["user"], "alice")
        self.assertEqual(self.sessions.get(other)["user"], "carol", "other users keep their sessions")
        self.assertEqual(self.sessions.active_users(), {"alice", "carol"})

    def test_command_line_reset_or_removal_ends_sessions(self):
        token = self.sessions.login("alice", OLD)
        self.users.add("alice", "reset by the admin", must_change=True)
        self.assertIsNone(self.sessions.get(token), "reset on the command line")
        token = self.sessions.login("alice", "reset by the admin")
        self.assertTrue(self.sessions.get(token)["must_change"])
        self.users.remove("alice")
        self.assertIsNone(self.sessions.get(token), "removed")
        self.assertEqual(self.sessions.active_users(), set())

    def test_wrong_current_password_counts_towards_the_lockout(self):
        token = self.sessions.login("alice", OLD)
        for _ in range(5):
            with self.assertRaises(AuthError):
                self.sessions.change_password(token, "wrong password!!", NEW)
        with self.assertRaisesRegex(AuthError, "Too many"):
            self.sessions.change_password(token, OLD, NEW)
        self.assertTrue(self.users.verify("alice", OLD), "nothing changed while locked")

    def test_an_unreadable_users_file_ends_sessions(self):
        token = self.sessions.login("alice", OLD)
        self.path.chmod(0o644)
        self.assertIsNone(self.sessions.get(token))


class CommandLineTests(unittest.TestCase):

    def test_adduser_forces_a_change_at_first_sign_in(self):
        with tempfile.TemporaryDirectory() as home, \
                mock.patch.dict("os.environ", {"DSSA_WEBUI_HOME": home}), \
                mock.patch("getpass.getpass", return_value="given by the admin"), \
                mock.patch("builtins.print"):
            self.assertEqual(cli.main(["adduser", "bob"]), 0)
            users = Users(Path(home) / "users.json")
            self.assertEqual(users.state("bob")[1], True)
            users.change_password("bob", "given by the admin", NEW)
            self.assertEqual(cli.main(["adduser", "bob"]), 0, "a reset")
            self.assertEqual(users.state("bob")[1], True)


class HttpAccountTests(HttpBase):

    def csrf_of(self, cookie, path="/account/password"):
        _, body = self.request("GET", path, cookie=cookie)
        return re.search(r'name="csrf" value="([^"]+)"', body).group(1)

    def change(self, cookie, current, new, again=None):
        token = self.csrf_of(cookie)
        body = urllib.parse.urlencode({"csrf": token, "current": current, "new": new,
                                       "again": new if again is None else again})
        return self.request("POST", "/account/password", body, cookie)

    def test_page_is_linked_and_needs_login(self):
        response, _ = self.request("GET", "/account/password")
        self.assertEqual(response.getheader("Location"), "/login")
        cookie = self.login()
        _, body = self.request("GET", "/", cookie=cookie)
        self.assertIn('href="/account/password">Change password</a>', body)
        _, body = self.request("GET", "/account/password", cookie=cookie)
        self.assertIn('autocomplete="current-password"', body)
        self.assertNotIn("Choose your own password before you continue", body)
        self.assertIn("Adding or removing users is done on the DSSA controller", body)
        self.assertNotIn('name="user"', body, "no field to manage other users")

    def test_change_signs_out_elsewhere_and_keeps_this_browser(self):
        cookie, elsewhere = self.login(), self.login()
        response, _ = self.change(cookie, OLD, NEW)
        self.assertEqual((response.status, response.getheader("Location")), (303, "/"))
        new_cookie = response.getheader("Set-Cookie").split(";")[0]
        self.assertEqual(self.request("GET", "/", cookie=new_cookie)[0].status, 200)
        for old in (cookie, elsewhere):
            self.assertEqual(self.request("GET", "/", cookie=old)[0].getheader("Location"), "/login")
        audit = [json.loads(line) for line in self.config.audit.read_text().splitlines()]
        self.assertEqual(audit[-1]["action"], "password_changed")
        self.assertNotIn(NEW, self.config.audit.read_text())
        self.assertNotIn(OLD, self.config.audit.read_text())

    def test_refusals_change_nothing(self):
        cookie = self.login()
        for current, new, again, message in (("wrong password!!", NEW, None, "current password is wrong"),
                                             (OLD, NEW, NEW + "x", "new passwords differ"),
                                             (OLD, "short", None, "at least 12")):
            with self.subTest(message=message):
                response, body = self.change(cookie, current, new, again)
                self.assertEqual(response.status, 400)
                self.assertIn(message, body)
                self.assertTrue(self.app.users.verify("alice", OLD))
                self.assertNotIn(NEW, body)

    def test_change_without_csrf_is_refused(self):
        cookie = self.login()
        response, _ = self.request("POST", "/account/password",
                                   urllib.parse.urlencode({"current": OLD, "new": NEW, "again": NEW}), cookie)
        self.assertEqual(response.status, 403)
        self.assertTrue(self.app.users.verify("alice", OLD))

    def test_forced_change_blocks_everything_else_until_done(self):
        self.app.users.add("alice", OLD, must_change=True)
        cookie = self.login()
        for path in ("/", "/servers", "/jobs", "/servers/ubuntu24/apps"):
            with self.subTest(path=path):
                response, _ = self.request("GET", path, cookie=cookie)
                self.assertEqual(response.getheader("Location"), "/account/password")
        _, body = self.request("GET", "/account/password", cookie=cookie)
        self.assertIn("Choose your own password before you continue", body)
        token = self.csrf_of(cookie)
        response, _ = self.request("POST", "/plan", f"csrf={token}&operation=install", cookie)
        self.assertEqual(response.getheader("Location"), "/account/password", "POSTs too")
        response, _ = self.change(cookie, OLD, NEW)
        new_cookie = response.getheader("Set-Cookie").split(";")[0]
        self.assertEqual(self.request("GET", "/", cookie=new_cookie)[0].status, 200)
        self.assertFalse(self.app.users.state("alice")[1])

    def test_forced_user_can_still_log_out(self):
        self.app.users.add("alice", OLD, must_change=True)
        cookie = self.login()
        token = self.csrf_of(cookie)
        response, _ = self.request("POST", "/logout", f"csrf={token}", cookie)
        self.assertEqual(response.getheader("Location"), "/login")
        self.assertEqual(self.request("GET", "/", cookie=cookie)[0].getheader("Location"), "/login")



class LockingTests(unittest.TestCase):
    """[HIGH] review 2026-12-01: concurrent writers (web UI and command line)
    must not lose updates or share a temporary file."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "users.json"
        Users(self.path).add("alice", OLD)

    def test_concurrent_adds_keep_every_user(self):
        names = [f"user{i}" for i in range(8)]
        errors = []

        def add(name):
            try:
                Users(self.path).add(name, OLD)  # its own instance, like another process
            except Exception as error:  # noqa: BLE001 - reported below
                errors.append(error)

        threads = [threading.Thread(target=add, args=(n,)) for n in names]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(Users(self.path).names(), sorted(["alice", *names]))

    def test_no_temporary_file_is_left_and_modes_are_private(self):
        users = Users(self.path)
        users.add("bob", OLD)
        users.change_password("bob", OLD, NEW)
        users.remove("bob")
        self.assertEqual(sorted(p.name for p in self.path.parent.iterdir()), ["users.json", "users.json.lock"])
        for name in ("users.json", "users.json.lock"):
            self.assertEqual(stat.S_IMODE((self.path.parent / name).stat().st_mode), 0o600, name)

    def test_a_failed_write_leaves_the_file_and_no_temporary(self):
        users = Users(self.path)
        with mock.patch("bridge.webui.auth.json.dump", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                users.add("bob", OLD)
        self.assertEqual(users.names(), ["alice"])
        self.assertEqual(sorted(p.name for p in self.path.parent.iterdir()), ["users.json", "users.json.lock"])

    def test_change_checks_the_current_password_under_the_lock(self):
        users = Users(self.path)
        # A command-line reset lands first: the old password no longer counts.
        Users(self.path).add("alice", "reset by the admin", must_change=True)
        with self.assertRaisesRegex(AuthError, "current password is wrong"):
            users.change_password("alice", OLD, NEW)
        self.assertTrue(users.verify("alice", "reset by the admin"), "the reset was not overwritten")

    def test_writers_wait_for_the_lock(self):
        users = Users(self.path)
        done = threading.Event()
        with users._locked():
            thread = threading.Thread(target=lambda: (Users(self.path).add("bob", OLD), done.set()))
            thread.start()
            self.assertFalse(done.wait(0.5), "blocked while another writer holds the lock")
        thread.join(10)
        self.assertTrue(done.is_set())
        self.assertIn("bob", users.names())


class PendingScanTests(HttpBase):
    """[MEDIUM] review 2026-12-01: a password change drops the user's host-key
    scans that are still awaiting confirmation."""

    def test_password_change_drops_only_the_users_pending_scans(self):
        self.app.pending.update({"a1": {"by": "alice", "host": "192.0.2.1"},
                                 "b1": {"by": "bob", "host": "192.0.2.2"}})
        cookie = self.login()
        _, body = self.request("GET", "/account/password", cookie=cookie)
        token = re.search(r'name="csrf" value="([^"]+)"', body).group(1)
        response, _ = self.request("POST", "/account/password",
                                   urllib.parse.urlencode({"csrf": token, "current": OLD, "new": NEW, "again": NEW}),
                                   cookie)
        self.assertEqual(response.status, 303)
        self.assertEqual(set(self.app.pending), {"b1"})

    def test_a_refused_change_keeps_them(self):
        self.app.pending["a1"] = {"by": "alice", "host": "192.0.2.1"}
        cookie = self.login()
        _, body = self.request("GET", "/account/password", cookie=cookie)
        token = re.search(r'name="csrf" value="([^"]+)"', body).group(1)
        self.request("POST", "/account/password",
                     urllib.parse.urlencode({"csrf": token, "current": "wrong password!!", "new": NEW, "again": NEW}),
                     cookie)
        self.assertEqual(set(self.app.pending), {"a1"})


if __name__ == "__main__":
    unittest.main()
