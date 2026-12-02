"""The bridge's JSON API on a Unix socket (0.5.0, Node.js frontend)."""

import http.client
import json
import os
import socket
import stat
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from bridge.webui.api import open_socket
from bridge.webui.app import App, Config, Handler

PASSWORD = "correct horse battery"
NEW = "a brand new passphrase"


class UnixConnection(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__("localhost", timeout=10)
        self.unix_path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(10)
        self.sock.connect(self.unix_path)


class ApiBase(unittest.TestCase):
    TESTING = False

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        patcher = mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(base / "state")})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.config = Config(base / "webui", testing=self.TESTING,
                             known_hosts=base / "known_hosts", master_key=base / "dssa_master_ed25519")
        self.app = App(self.config)
        self.app.users.add("alice", PASSWORD)
        self.config.inventory.write_text("{}")  # list_targets is mocked below
        self.socket_path = str(base / "api.sock")
        self.server = open_socket(self.app, self.socket_path)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        targets = [{"target_id": "ubuntu24", "host": "192.0.2.24", "lab": True}]
        for name, value in (("list_targets", targets),
                            ("read_record", {"schema_version": "1.0", "components": {
                                "git": {"how": "adopted", "recorded_at": "2026-12-01T00:00:00Z",
                                        "packages": [{"package": "git", "version": "1:2.43"}]}}})):
            patcher = mock.patch(f"bridge.components.run.{name}", return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def call(self, method, path, body=None, token=None, csrf=None, raw=None):
        conn = UnixConnection(self.socket_path)
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if csrf:
            headers["X-DSSA-CSRF"] = csrf
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        conn.request(method, path, body=data, headers=headers)
        response = conn.getresponse()
        value = json.loads(response.read() or b"null")
        conn.close()
        return response.status, value

    def login(self, password=PASSWORD):
        status, value = self.call("POST", "/api/login", {"user": "alice", "password": password})
        self.assertEqual(status, 200, value)
        return value["token"], value["csrf"]


class ApiTests(ApiBase):

    def test_socket_is_private(self):
        mode = os.stat(self.socket_path).st_mode
        self.assertTrue(stat.S_ISSOCK(mode))
        self.assertEqual(stat.S_IMODE(mode), 0o660)

    def test_login_returns_a_session_and_me(self):
        status, value = self.call("POST", "/api/login", {"user": "alice", "password": PASSWORD})
        self.assertEqual(status, 200)
        self.assertEqual((value["user"], value["must_change"], value["mode"]), ("alice", False, "release"))
        status, me = self.call("GET", "/api/me", token=value["token"])
        self.assertEqual((status, me["user"], me["csrf"]), (200, "alice", value["csrf"]))
        self.assertRegex(me["version"], r"^\d+\.\d+\.\d+$")

    def test_wrong_password_is_401_and_audited(self):
        status, value = self.call("POST", "/api/login", {"user": "alice", "password": "wrong password!!"})
        self.assertEqual((status, value["error"]), (401, "login_failed"))
        self.assertIn("login_failed", self.config.audit.read_text())
        self.assertNotIn("wrong password", self.config.audit.read_text())

    def test_no_session_is_401_json_not_a_redirect(self):
        for method, path in (("GET", "/api/me"), ("GET", "/api/servers"), ("POST", "/api/logout")):
            status, value = self.call(method, path, token="nope")
            self.assertEqual((status, value["error"]), (401, "session_expired"), path)

    def test_changes_need_the_csrf_token(self):
        token, _ = self.login()
        status, value = self.call("POST", "/api/logout", {}, token=token)
        self.assertEqual((status, value["error"]), (403, "csrf"))
        status, value = self.call("POST", "/api/logout", {}, token=token, csrf="wrong")
        self.assertEqual(status, 403)

    def test_forced_change_gates_everything_else(self):
        self.app.users.add("alice", PASSWORD, must_change=True)
        token, csrf = self.login()
        for path in ("/api/servers", "/api/jobs", "/api/servers/ubuntu24"):
            status, value = self.call("GET", path, token=token)
            self.assertEqual((status, value["error"]), (403, "password_change_required"), path)
        self.assertEqual(self.call("GET", "/api/me", token=token)[1]["must_change"], True)
        status, value = self.call("POST", "/api/account/password",
                                  {"current": PASSWORD, "new": NEW, "again": NEW}, token=token, csrf=csrf)
        self.assertEqual(status, 200, value)
        self.assertEqual((value["must_change"], value["flash"]), (False, "password_changed"))
        self.assertEqual(self.call("GET", "/api/servers", token=value["token"])[0], 200)
        self.assertEqual(self.call("GET", "/api/me", token=token)[0], 401, "the old session ended")

    def test_password_refusals(self):
        token, csrf = self.login()
        for body, message in (({"current": PASSWORD, "new": NEW, "again": NEW + "x"}, "differ"),
                              ({"current": "wrong password!!", "new": NEW, "again": NEW}, "current password"),
                              ({"current": PASSWORD, "new": "short", "again": "short"}, "at least 12")):
            status, value = self.call("POST", "/api/account/password", body, token=token, csrf=csrf)
            self.assertEqual(status, 400)
            self.assertIn(message, value["message"])
        self.assertTrue(self.app.users.verify("alice", PASSWORD))

    def test_logout_ends_the_session(self):
        token, csrf = self.login()
        self.assertEqual(self.call("POST", "/api/logout", {}, token=token, csrf=csrf)[0], 200)
        self.assertEqual(self.call("GET", "/api/me", token=token)[0], 401)

    def test_servers_jobs_and_server_record(self):
        token, _ = self.login()
        status, value = self.call("GET", "/api/servers", token=token)
        self.assertEqual(value, {"servers": [{"target_id": "ubuntu24", "host": "192.0.2.24"}]}, "no lab in release")
        self.assertEqual(self.call("GET", "/api/jobs", token=token), (200, {"jobs": []}))
        status, value = self.call("GET", "/api/servers/ubuntu24", token=token)
        self.assertEqual(status, 200)
        self.assertEqual(value["components"][0]["id"], "git")
        status, value = self.call("GET", "/api/servers/nosuch", token=token)
        self.assertEqual((status, value["error"]), (404, "not_found"))
        status, value = self.call("GET", "/api/servers/Bad%20Name", token=token)
        self.assertEqual(status, 400)

    def test_bad_requests(self):
        token, _ = self.login()
        self.assertEqual(self.call("GET", "/api/nothing", token=token)[0], 404)
        status, value = self.call("POST", "/api/login", raw=b"{not json")
        self.assertEqual((status, value["error"]), (400, "bad_json"))
        status, value = self.call("POST", "/api/login", {"user": 1, "password": []})
        self.assertEqual(status, 400)

    def test_api_session_is_the_python_pages_session(self):
        token, _ = self.login()
        handler = type("H", (Handler,), {"app": self.app, "secure": False})
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        conn = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=10)
        conn.request("GET", "/servers", headers={"Cookie": f"dssa_session={token}"})
        response = conn.getresponse()
        self.assertEqual(response.status, 200)
        self.assertIn("ubuntu24", response.read().decode())

    def test_workspace_flash_is_shown_once_as_plain_text(self):
        token, _ = self.login()
        from bridge.webui import pending_cleanup_view as view
        self.app.sessions.set_flash(token, view.flash("end", "stale", "<web1>"))
        status, value = self.call("GET", "/api/workspace", token=token)
        self.assertEqual(status, 200)
        self.assertEqual(value["flash"]["text"], "That access to <web1> has already ended, so nothing was removed.")
        self.assertEqual((value["temporary"], value["pending"]), ([], []))
        self.assertIsNone(self.call("GET", "/api/workspace", token=token)[1]["flash"])

    def test_apps_view(self):
        token, _ = self.login()
        status, value = self.call("GET", "/api/servers/ubuntu24/apps", token=token)
        self.assertEqual(status, 200, value)
        self.assertEqual((value["record_known"], value["recorded"]), (True, {"git": "adopted"}))
        self.assertFalse(value["lab"], "release mode")
        self.assertFalse(value["testing"])
        self.assertIn("git", {a["id"] for a in value["catalog"]})
        self.assertFalse(any(a["draft"] for a in value["catalog"]), "release: no draft-only components")
        self.assertEqual([o["id"] for o in value["operations"]], ["install", "adopt", "update", "remove"])
        self.assertEqual(self.call("GET", "/api/servers/nosuch/apps", token=token)[0], 404)
        self.assertEqual(self.call("GET", "/api/servers/Bad!/apps", token=token)[0], 400)

    def test_plan_creation(self):
        token, csrf = self.login()
        with mock.patch.object(self.app, "make_app_plan", return_value="plan-1") as make:
            status, value = self.call("POST", "/api/servers/ubuntu24/plan", {
                "components": ["git", "git", "nginx"], "operations": ["install"], "allow_draft": "1"},
                token=token, csrf=csrf)
        self.assertEqual((status, value), (200, {"plan_id": "plan-1"}))
        make.assert_called_once_with("alice", "ubuntu24", ["git", "nginx"], "install", False)
        status, value = self.call("POST", "/api/servers/ubuntu24/plan",
                                  {"components": ["git"], "operations": ["install", "remove"]}, token=token, csrf=csrf)
        self.assertEqual((status, value["message"]), (400, "Choose exactly one action."))
        status, _ = self.call("POST", "/api/servers/ubuntu24/plan",
                              {"components": "git", "operations": ["install"]}, token=token, csrf=csrf)
        self.assertEqual(status, 400)
        status, value = self.call("POST", "/api/servers/ubuntu24/plan",
                                  {"components": ["nosuchapp"], "operations": ["install"]}, token=token, csrf=csrf)
        self.assertEqual((status, value["message"]), (400, "Unknown application."))
        status, value = self.call("POST", "/api/servers/ubuntu24/plan",
                                  {"components": ["git"], "operations": ["install"]}, token=token)
        self.assertEqual((status, value["error"]), (403, "csrf"))
        error = ValueError("Plan refused.")
        error.issues = ["first issue", "Plan refused."]
        with mock.patch.object(self.app, "make_app_plan", side_effect=error):
            status, value = self.call("POST", "/api/servers/ubuntu24/plan",
                                      {"components": ["git"], "operations": ["install"]}, token=token, csrf=csrf)
        self.assertEqual((status, value["issues"]), (400, ["first issue"]))

    PLAN_ID = "0123abcd-0000-4000-8000-00000000beef"

    def test_plan_calls_and_refusals(self):
        token, csrf = self.login()
        self.assertEqual(self.call("GET", "/api/plans/not-a-plan", token=token)[0], 400)
        with mock.patch("bridge.webui.report_view.get_view", return_value={"historical": True}):
            self.assertEqual(self.call("GET", f"/api/plans/{self.PLAN_ID}", token=token), (200, {"historical": True}))
        base = f"/api/plans/{self.PLAN_ID}"
        with mock.patch.object(self.app, "approve") as approve:
            self.assertEqual(self.call("POST", base + "/approve", {"names": {"nginx": "nginx"}, "reviewed": "1"},
                                       token=token, csrf=csrf)[0], 200)
            approve.assert_called_with("alice", self.PLAN_ID, {"nginx": "nginx", "_confirm": ""})  # only true confirms
            self.call("POST", base + "/approve", {"names": {}, "reviewed": True}, token=token, csrf=csrf)
            approve.assert_called_with("alice", self.PLAN_ID, {"_confirm": "APPROVE"})
            status, _ = self.call("POST", base + "/approve", {"names": {"nginx": 1}}, token=token, csrf=csrf)
            self.assertEqual(status, 400)
        from bridge.components.approval import ApprovalError
        with mock.patch.object(self.app, "start_apply", side_effect=ApprovalError("Apply refused: expired.")):
            status, value = self.call("POST", base + "/apply", {}, token=token, csrf=csrf)
        self.assertEqual((status, value["message"]), (400, "Apply refused: expired."))
        self.assertEqual(self.call("POST", base + "/apply", {}, token=token)[0], 403, "CSRF")
        self.assertEqual(self.call("POST", base + "/delete", {}, token=token, csrf=csrf)[0], 404)

    def test_job_calls(self):
        token, csrf = self.login()
        job = mock.Mock(id="00112233aabbccdd", kind="apply", plan_id=self.PLAN_ID, target="ubuntu24", user="alice")
        job.view.return_value = {"offset": 3, "text": "abc", "running": False, "exit_code": 0}
        self.app.jobs._jobs[job.id] = job
        base = f"/api/jobs/{job.id}"
        self.assertEqual(self.call("GET", base, token=token)[1]["kind"], "apply")
        self.assertEqual(self.call("GET", base + "/poll?offset=2", token=token)[1]["text"], "abc")
        job.view.assert_called_with(2)
        self.assertEqual(self.call("GET", base + "/poll?offset=-1", token=token)[0], 404)
        self.assertEqual(self.call("GET", "/api/jobs/0000000000000000", token=token)[0], 404)
        self.assertEqual(self.call("POST", base + "/input", {"line": "pw"}, token=token, csrf=csrf), (200, {"sent": True}))
        job.send.assert_called_once_with("pw")
        self.assertEqual(self.call("POST", base + "/input", {"line": 5}, token=token, csrf=csrf)[0], 400)
        job.user = "bob"
        status, value = self.call("POST", base + "/input", {"line": "pw"}, token=token, csrf=csrf)
        self.assertEqual((status, value["message"]), (400, "Only bob, who started this run, can type into it."))
        with mock.patch.object(self.app, "may_see", return_value=False):
            self.assertEqual(self.call("GET", base, token=token)[0], 404, "another user's run is not found")

    def test_forced_change_blocks_plans_and_jobs(self):
        self.app.users.add("alice", PASSWORD, must_change=True)
        token, _ = self.login()
        for path in (f"/api/plans/{self.PLAN_ID}", "/api/jobs/00112233aabbccdd/poll?offset=0", "/api/workspace"):
            self.assertEqual(self.call("GET", path, token=token)[1]["error"], "password_change_required", path)

    def test_scan_enrol_end_and_retry(self):
        import time as clock
        from bridge.webui.enrol import EnrolError
        token, csrf = self.login()
        good = {"name": "web2", "host": "192.0.2.2", "port": "", "user": "root", "save": True, "lab": True}
        keys = [{"line": "x", "type": "ssh-ed25519", "fingerprint": "SHA256:a"}]
        with mock.patch("bridge.webui.enrol.scan", return_value=keys) as scan:
            status, value = self.call("POST", "/api/servers/scan", good, token=token, csrf=csrf)
            self.assertEqual(status, 200, value)
            self.assertEqual((value["port"], value["save"], value["keys"]), (22, True, [{"type": "ssh-ed25519", "fingerprint": "SHA256:a"}]))
            self.assertFalse(self.app.pending[value["pending"]]["lab"], "release: never a lab server")
            status, value = self.call("POST", "/api/servers/scan", {**good, "name": "ubuntu24"}, token=token, csrf=csrf)
            self.assertEqual((status, value["error"]), (409, "name_refused"))
            self.assertEqual(value["segments"], [["text", "The server name ubuntu24 is not available. Choose a "
                                                          "different server name, or try again later."]])
            self.assertEqual(value["values"]["host"], "192.0.2.2")
            self.assertEqual(self.call("POST", "/api/servers/scan", {**good, "name": "Bad"}, token=token, csrf=csrf)[0], 400)
            self.assertEqual(self.call("POST", "/api/servers/scan", {**good, "save": "1"}, token=token, csrf=csrf)[0], 400)
            self.assertEqual(self.call("POST", "/api/servers/scan", {**good, "port": 22}, token=token, csrf=csrf)[0], 400)
            self.assertEqual(scan.call_count, 1, "refusals happen before any network step")
        with mock.patch("bridge.webui.enrol.scan", side_effect=EnrolError("No host key could be read from 192.0.2.2:22.")):
            status, value = self.call("POST", "/api/servers/scan", good, token=token, csrf=csrf)
        self.assertEqual((status, value["message"]), (400, "No host key could be read from 192.0.2.2:22."))
        self.app.pending["p1"] = {"host": "h", "port": 22, "user": "u", "name": "web2", "lab": False, "keys": [],
                                  "save": False, "by": "alice", "at": clock.time()}
        with mock.patch.object(self.app, "add_temporary", return_value={"target_id": "web2"}):
            status, value = self.call("POST", "/api/servers/enrol", {"pending": "p1", "password": "s3cret!",
                                                                     "fingerprint": "SHA256:a"}, token=token, csrf=csrf)
        self.assertEqual((status, value), (200, {"target_id": "web2", "temporary": True}))
        status, value = self.call("POST", "/api/servers/enrol", {"pending": "p1", "password": "s3cret!", "fingerprint": "x"},
                                  token=token, csrf=csrf)
        self.assertEqual((status, value["message"]), (400, "The host key check expired; start again."))
        self.assertNotIn("s3cret", json.dumps(value))
        self.app.pending["p2"] = {**self.app.pending.get("p2", {}), "host": "h", "port": 22, "user": "u", "name": "web2",
                                  "lab": False, "keys": [], "save": False, "by": "bob", "at": clock.time()}
        self.assertEqual(self.call("POST", "/api/servers/enrol", {"pending": "p2", "password": "x", "fingerprint": "x"},
                                   token=token, csrf=csrf)[0], 400, "another user's host-key check")
        with mock.patch.object(self.app, "end_temporary_result", return_value=("stale", None)) as end:
            self.assertEqual(self.call("POST", "/api/servers/tmp1/end", {"connection": "t1"}, token=token, csrf=csrf), (200, {}))
        end.assert_called_once_with("alice", "tmp1", "ended by the user", "t1")
        self.assertEqual(self.call("GET", "/api/workspace", token=token)[1]["flash"]["text"],
                         "That access to tmp1 has already ended, so nothing was removed.")
        with mock.patch.object(self.app, "retry_cleanup", return_value=("refused", None)):
            self.call("POST", "/api/servers/tmp1/cleanup/retry", {"connection": "t1"}, token=token, csrf=csrf)
        self.assertNotIn("tmp1", self.call("GET", "/api/workspace", token=token)[1]["flash"]["text"])
        self.assertEqual(self.call("POST", "/api/servers/tmp1/end", {"connection": 5}, token=token, csrf=csrf)[0], 400)
        self.assertEqual(self.call("POST", "/api/servers/tmp1/end", {"connection": "t1"}, token=token)[0], 403)


class TestingModeApiTests(ApiBase):
    TESTING = True

    def test_testing_mode_reports_lab(self):
        token, _ = self.login()
        self.assertEqual(self.call("GET", "/api/me", token=token)[1]["mode"], "testing")
        self.assertEqual(self.call("GET", "/api/servers", token=token)[1]["servers"][0]["lab"], True)


if __name__ == "__main__":
    unittest.main()
