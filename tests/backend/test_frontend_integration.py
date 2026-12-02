"""The real Node.js frontend in front of the real Python bridge (0.5.0).

One Python App serves its pages on loopback and its JSON API on a Unix
socket; the Node.js frontend (Node 22, no npm packages) is started as a
separate process, as in deployment. Skipped when no Node.js 22 is found.
"""

import http.client
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.parse
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from bridge.webui.api import open_socket
from bridge.webui.app import App, Config, Handler

ROOT = Path(__file__).resolve().parents[2]
PASSWORD = "correct horse battery"
NEW = "a brand new passphrase"


def node_binary():
    for candidate in (os.environ.get("DSSA_NODE"), shutil.which("node"), str(Path.home() / ".local/bin/node")):
        if candidate and Path(candidate).exists():
            try:
                major = subprocess.run([candidate, "--version"], capture_output=True, text=True,
                                       timeout=10).stdout.strip().lstrip("v").split(".")[0]
            except OSError:
                continue
            if major.isdigit() and int(major) >= 22:
                return candidate
    return None


NODE = node_binary()


class FrontendBase(unittest.TestCase):
    """The Python pages and API, and the Node.js frontend in front of them.
    DRAFT_ONLY: components marked draft only in a copy of the definitions
    (the real tree has none since the panel hold closure, 2026-12-01)."""
    TESTING = False
    DRAFT_ONLY = ()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        patcher = mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(base / "state")})
        patcher.start()
        self.addCleanup(patcher.stop)
        definitions = None
        if self.DRAFT_ONLY:
            shutil.copytree(ROOT / "definitions", base / "definitions")
            definitions = base / "definitions/components"
            for component in self.DRAFT_ONLY:
                data = json.loads((definitions / f"{component}.json").read_text())
                for variant in data["variants"]:
                    variant["support"] = "draft"
                (definitions / f"{component}.json").write_text(json.dumps(data))
        self.config = Config(base / "webui", definitions_dir=definitions, testing=self.TESTING,
                             known_hosts=base / "known_hosts", master_key=base / "dssa_master_ed25519")
        self.app = App(self.config)
        self.addCleanup(self.app.shares.detach)
        self.app.users.add("alice", PASSWORD)
        self.config.inventory.write_text("{}")
        for name, value in (("list_targets", [{"target_id": "web1", "host": "192.0.2.1", "lab": True}]),
                            ("read_record", {"schema_version": "1.0", "components": {}})):
            patcher = mock.patch(f"bridge.components.run.{name}", return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        # The Python pages (loopback, plain HTTP behind the frontend) and the API.
        handler = type("H", (Handler,), {"app": self.app, "secure": False})
        self.pages = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.pages.serve_forever, daemon=True).start()
        self.addCleanup(self.pages.server_close)
        self.addCleanup(self.pages.shutdown)
        socket_path = str(base / "bridge.sock")
        self.api = open_socket(self.app, socket_path)
        threading.Thread(target=self.api.serve_forever, daemon=True).start()
        self.addCleanup(self.api.server_close)
        self.addCleanup(self.api.shutdown)
        # The Node.js frontend, as deployed.
        with __import__("socket").socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        env = {"PATH": os.environ.get("PATH", ""), "DSSA_BRIDGE_SOCKET": socket_path,
               "DSSA_PAGES_URL": f"http://127.0.0.1:{self.pages.server_address[1]}",
               "DSSA_FRONTEND_PORT": str(self.port), "DSSA_FRONTEND_SECURE": "1"}
        self.node = subprocess.Popen([NODE, str(ROOT / "frontend/src/server.mjs")], env=env,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(self.stop_node)
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                self.request("GET", "/login")
                break
            except OSError:
                time.sleep(0.1)
        else:
            self.fail("the frontend did not start: " + self.node.stderr.read())

    def stop_node(self):
        self.node.terminate()
        try:
            self.node.wait(10)
        except subprocess.TimeoutExpired:
            self.node.kill()
        for stream in (self.node.stdout, self.node.stderr):
            stream.close()

    def request(self, method, path, fields=None, cookie=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        headers = {"Content-Type": "application/x-www-form-urlencoded"}
        if cookie:
            headers["Cookie"] = cookie
        conn.request(method, path, body=urllib.parse.urlencode(fields) if fields is not None else None,
                     headers=headers)
        response = conn.getresponse()
        body = response.read().decode()
        conn.close()
        return response, body

    def login(self, password=PASSWORD):
        response, _ = self.request("POST", "/login", {"user": "alice", "password": password})
        self.assertEqual(response.status, 303)
        return response, response.getheader("Set-Cookie").split(";")[0]

    def direct(self, path, cookie, fields=None):
        """The same page straight from the Python pages, bypassing Node."""
        conn = http.client.HTTPConnection("127.0.0.1", self.pages.server_address[1], timeout=15)
        if fields is not None:
            conn.request("POST", path, body=urllib.parse.urlencode(fields), headers={
                "Cookie": cookie, "Content-Type": "application/x-www-form-urlencoded"})
        else:
            conn.request("GET", path, headers={"Cookie": cookie})
        response = conn.getresponse()
        body = response.read().decode()
        conn.close()
        return response, body



@unittest.skipUnless(NODE, "Node.js 22 is not installed")
class FrontendIntegrationTests(FrontendBase):

    def test_login_ported_pages_and_forwarded_pages_share_one_session(self):
        response, cookie = self.login()
        self.assertIn("Secure", response.getheader("Set-Cookie"))
        response, body = self.request("GET", "/servers", cookie=cookie)
        self.assertEqual(response.status, 200)
        self.assertIn('<a href="/servers/web1">web1</a>', body)
        self.assertNotIn(">Kind</th>", body, "release mode")
        self.assertIn("DSSA ", body)
        # Not yet ported: the Python page, through the frontend, same session.
        response, body = self.request("GET", "/servers/add", cookie=cookie)
        self.assertEqual(response.status, 200)
        self.assertIn('action="/servers/scan"', body)
        self.assertNotIn('name="lab"', body)
        self.assertEqual(response.getheader("X-Frame-Options"), "DENY")
        self.assertTrue(response.getheader("Strict-Transport-Security"))

    def test_forced_change_end_to_end(self):
        self.app.users.add("alice", PASSWORD, must_change=True)
        response, cookie = self.login()
        self.assertEqual(response.getheader("Location"), "/account/password")
        for path in ("/servers", "/", "/servers/add"):  # ported and forwarded alike
            response, _ = self.request("GET", path, cookie=cookie)
            self.assertEqual(response.getheader("Location"), "/account/password", path)
        _, page = self.request("GET", "/account/password", cookie=cookie)
        csrf = re.search(r'name="csrf" value="([^"]+)"', page).group(1)
        response, _ = self.request("POST", "/account/password",
                                   {"csrf": csrf, "current": PASSWORD, "new": NEW, "again": NEW}, cookie)
        self.assertEqual(response.status, 303)
        fresh = response.getheader("Set-Cookie").split(";")[0]
        self.assertEqual(self.request("GET", "/", cookie=fresh)[0].status, 200, "workspace")
        self.assertEqual(self.request("GET", "/servers", cookie=cookie)[0].getheader("Location"), "/login")
        audit = [json.loads(line)["action"] for line in self.config.audit.read_text().splitlines()]
        self.assertIn("password_changed", audit)
        self.assertNotIn(NEW, self.config.audit.read_text())

    def test_logout_through_the_frontend_ends_the_bridge_session(self):
        _, cookie = self.login()
        _, page = self.request("GET", "/servers", cookie=cookie)
        csrf = re.search(r'name="csrf" value="([^"]+)"', page).group(1)
        response, _ = self.request("POST", "/logout", {"csrf": csrf}, cookie)
        self.assertEqual(response.getheader("Location"), "/login")
        self.assertEqual(self.app.sessions.active_users(), set())

    def test_ported_screens_match_the_python_pages_byte_for_byte(self):
        from bridge.webui import pending_cleanup_view as view
        _, cookie = self.login()
        token = cookie.split("=", 1)[1]
        for path in ("/", "/servers/web1/apps", "/servers/web1/apps?sel=git&sel=nginx&app=git",
                     "/servers/web1/apps?q=nginx&category=webserver&sel=git",
                     "/servers/web1/apps?q=zzzz", "/servers/web1/apps?category=nosuch&app=nosuch"):
            node, node_body = self.request("GET", path, cookie=cookie)
            python, python_body = self.direct(path, cookie)
            self.assertEqual(node.getheader("X-DSSA-Served-By"), "frontend", path)
            self.assertEqual((node.status, node_body), (python.status, python_body), path)
        # The flash is shown once: the same flash, once through each side.
        bodies = []
        for fetch in (lambda: self.request("GET", "/", cookie=cookie), lambda: self.direct("/", cookie)):
            self.app.sessions.set_flash(token, view.flash("retry", "pending_present", "web1", 1_800_000_000))
            bodies.append(fetch()[1])
        self.assertIn('id="flash"', bodies[0])
        self.assertEqual(bodies[0], bodies[1])

    def test_parity_with_temporary_servers_pending_cleanups_and_records(self):
        _, cookie = self.login()
        temps = [{"target_id": "tmp1", "host": "192.0.2.9", "tag": "t<1>", "expires": 1_800_000_000}]
        pending = [dict(target_id=f"old{i}", host="192.0.2.8", tag=f"g{i}", state=state, expires=expires)
                   for i, (state, expires) in enumerate([("removing", 1_800_000_000), ("pending", 1_000),
                                                         ("retiring", 1_800_000_000), ("expired_retiring", 1_000),
                                                         ("needs_repair", None), ("needs_repair", 1_000)])]
        record = {"schema_version": "1.0", "components": {"git": {"how": "adopted"}, "nginx": {"how": "installed"}}}
        with mock.patch.object(self.app, "temporary_of", return_value=temps), \
                mock.patch.object(self.app, "pending_cleanup_of", return_value=pending), \
                mock.patch("bridge.components.run.read_record", return_value=record):
            self.app.records.clear()
            for path in ("/", "/servers/web1/apps?sel=git&sel=nginx", "/servers/web1/apps?sel=git&sel=curl&app=nginx"):
                node, node_body = self.request("GET", path, cookie=cookie)
                python, python_body = self.direct(path, cookie)
                self.assertEqual((node.status, node_body), (python.status, python_body), path)
            self.assertIn("Needs host repair", node_body if path == "/" else self.request("GET", "/", cookie=cookie)[1])
        with mock.patch("bridge.components.run.read_record", side_effect=__import__(
                "bridge.components.run", fromlist=["RunError"]).RunError("Could not log in to web1.")):
            self.app.records.clear()
            node_body = self.request("GET", "/servers/web1/apps", cookie=cookie)[1]
            self.assertEqual(node_body, self.direct("/servers/web1/apps", cookie)[1])
            self.assertIn("Installed state unavailable: Could not log in to web1. Every", node_body)

    def test_plan_creation_through_the_frontend(self):
        _, cookie = self.login()
        _, page = self.request("GET", "/servers/web1/apps", cookie=cookie)
        csrf = re.search(r'name="csrf" value="([^"]+)"', page).group(1)
        with mock.patch.object(self.app, "make_app_plan", return_value="abc123") as make:
            response, _ = self.request("POST", "/servers/web1/plan",
                                       {"csrf": csrf, "component": "git", "operation": "install"}, cookie)
        self.assertEqual((response.status, response.getheader("Location")), (303, "/plans/abc123"))
        make.assert_called_once_with("alice", "web1", ["git"], "install", False)
        response, body = self.request("POST", "/servers/web1/plan",
                                      {"csrf": csrf, "component": "nosuchapp", "operation": "install"}, cookie)
        self.assertEqual(response.status, 400)
        self.assertIn("Unknown application.", body)
        self.assertIn('<a href="/servers/web1/apps">Back</a>', body)

    PLAN_ID = "0123abcd-0000-4000-8000-00000000beef"

    def stored_plan(self, runnable=("nginx", "git")):
        return {"plan_id": self.PLAN_ID, "operation": "install", "package_manager": "apt", "created_at": "2026-12-01T10:00:00Z",
                "all_or_nothing": True, "runnable": list(runnable),
                "target": {"target_id": "web1", "host_key_sha256": "SHA256:<k>"},
                "steps": [{"component": "nginx", "variant_id": "apt-os", "support": "supported", "action": "INSTALL",
                           "reasons": ["Not installed.", "<b>escaped</b>"]},
                          {"component": "git", "variant_id": "", "support": "supported", "action": "SKIP",
                           "reasons": ["Already installed."]},
                          {"component": "aapanel", "variant_id": "apt-vendor", "support": "draft", "action": "REVIEW",
                           "reasons": ["Draft."]}]}

    def plan_scenario(self, plan, check, approver=None, already=None, risky=()):
        stack = __import__("contextlib").ExitStack()
        stack.enter_context(mock.patch("bridge.components.run.load_plan", return_value=(b"{}", plan, Path("/x"))))
        stack.enter_context(mock.patch.object(self.app, "check", return_value=(b"{}", plan, Path("/x"), [], check)))
        stack.enter_context(mock.patch.object(self.app, "historical", return_value=False))
        stack.enter_context(mock.patch("bridge.webui.app.approver", return_value=approver))
        stack.enter_context(mock.patch("bridge.webui.app.already_run_summary", return_value=already))
        stack.enter_context(mock.patch("bridge.components.risk.risky_steps", return_value=list(risky)))
        return stack

    def assert_plan_parity(self, cookie, label):
        path = f"/plans/{self.PLAN_ID}"
        node, node_body = self.request("GET", path, cookie=cookie)
        python, python_body = self.direct(path, cookie)
        self.assertEqual(node.getheader("X-DSSA-Served-By"), "frontend", label)
        self.assertEqual((node.status, node_body), (python.status, python_body), label)
        return node_body

    def test_plan_page_parity_in_every_state(self):
        from bridge.components.approval import default_state_dir
        _, cookie = self.login()
        passed = {"passed": True, "verification_only": False, "issues": []}
        approvals = default_state_dir() / "approvals" / self.PLAN_ID
        with self.plan_scenario(self.stored_plan(), {**passed, "verification_only": True}):
            self.assertIn("Run verification", self.assert_plan_parity(cookie, "verify"))
        with self.plan_scenario(self.stored_plan(), passed, risky=[("nginx", "install <nginx>", ["Careful & <slow>"])]):
            body = self.assert_plan_parity(cookie, "approve")
            self.assertIn('name="name_nginx"', body)
            self.assertIn('name="reviewed"', body)
        with self.plan_scenario(self.stored_plan(runnable=()), {"passed": False, "verification_only": False,
                                "issues": ["Nothing in the plan is runnable.", "Host key <changed>."]}):
            body = self.assert_plan_parity(cookie, "nothing runnable")
            self.assertIn("Nothing in this plan can run", body)
            self.assertNotIn("Nothing in the plan is runnable.", body)
        with self.plan_scenario(self.stored_plan(), {"passed": False, "verification_only": False, "release_refused": True,
                                                     "issues": ["This plan was made in testing mode."]}):
            body = self.assert_plan_parity(cookie, "release refused")
            self.assertNotIn("/apply", body)
        approvals.mkdir(parents=True)
        (approvals / "approval.json").write_text("{}")
        with self.plan_scenario(self.stored_plan(), passed, approver="bob"):
            self.assertIn("only bob can apply it", self.assert_plan_parity(cookie, "approved by another"))
        with self.plan_scenario(self.stored_plan(), passed, approver="alice"):
            body = self.assert_plan_parity(cookie, "apply")
            self.assertIn("<button>Apply</button>", body)
            self.assertNotIn("Resume rollback", body)
        (approvals / "consumed").write_text("")
        with self.plan_scenario(self.stored_plan(), passed, approver="alice"):
            self.assertIn("Resume rollback", self.assert_plan_parity(cookie, "started"))
        with self.plan_scenario(self.stored_plan(), passed, already={"status": "completed", "outcomes": "nginx: <installed>"}):
            # A plan that ran shows its saved report and the owner's password
            # link: the Python page's until step 7, forwarded unchanged.
            response, body = self.request("GET", f"/plans/{self.PLAN_ID}", cookie=cookie)
            self.assertEqual(response.getheader("X-DSSA-Served-By"), "frontend")
            self.assertIn("Already run", body)
            self.assertIn("Saved run report", body)
        with self.plan_scenario(self.stored_plan(), passed), \
                mock.patch.object(self.app, "historical", return_value=True), \
                mock.patch.object(self.app, "plan_owners", {self.PLAN_ID: {"owner": "alice", "target": "web1", "connection": None}}), \
                mock.patch.object(self.app, "connection_host", return_value=None):
            response, body = self.request("GET", f"/plans/{self.PLAN_ID}", cookie=cookie)
            self.assertEqual(response.getheader("X-DSSA-Served-By"), "frontend", body[-600:])
            self.assertIn("Saved run report", body)
        response, _ = self.request("GET", "/plans/" + "f" * 36, cookie=cookie)
        self.assertEqual(response.getheader("X-DSSA-Served-By"), "frontend")

    def test_batch_form_and_creation_use_native_bridge_contract(self):
        _, cookie = self.login()
        response, body = self.request("GET", "/batch", cookie=cookie)
        self.assertEqual(response.status, 200)
        self.assertEqual(response.getheader("X-DSSA-Served-By"), "frontend")
        self.assertIn('action="/plan"', body)
        self.assertNotIn('name="allow_draft"', body)
        token = re.search(r'name="csrf" value="([^"]+)"', body).group(1)
        with mock.patch.object(self.app, "make_plans", return_value=[self.PLAN_ID]) as make:
            response, _ = self.request("POST", "/plan", {"csrf": token, "targets": "web1", "components": "git", "operation": "install"}, cookie)
        self.assertEqual(response.status, 303)
        self.assertEqual(response.getheader("Location"), f"/plans/{self.PLAN_ID}")
        make.assert_called_once_with("alice", ["web1"], ["git"], "install", False, False)

    def test_native_batch_details_keep_hashes_and_owner_boundary(self):
        _, cookie = self.login()
        bid = self.app.new_batch("alice", [self.PLAN_ID])
        with self.plan_scenario(self.stored_plan(), {"passed": True, "verification_only": False, "issues": []}):
            response, body = self.request("GET", f"/batches/{bid}", cookie=cookie)
            self.assertEqual(response.status, 200)
            self.assertEqual(response.getheader("X-DSSA-Served-By"), "frontend")
            self.assertIn("Plan hash", body)
            self.app.users.add("bob", "another long password")
            other = "dssa_session=" + self.app.sessions.login("bob", "another long password")
            response, body = self.request("GET", f"/batches/{bid}", cookie=other)
            self.assertEqual(response.status, 404)
            self.assertNotIn("Plan hash", body)

    def test_approve_apply_report_through_the_frontend(self):
        _, cookie = self.login()
        _, page = self.request("GET", "/servers/web1/apps", cookie=cookie)
        csrf = re.search(r'name="csrf" value="([^"]+)"', page).group(1)
        base = f"/plans/{self.PLAN_ID}"
        with mock.patch.object(self.app, "approve") as approve:
            response, _ = self.request("POST", base + "/approve", {"csrf": csrf, "name_nginx": "nginx", "reviewed": "1"}, cookie)
        self.assertEqual((response.status, response.getheader("Location")), (303, base))
        approve.assert_called_once_with("alice", self.PLAN_ID, {"nginx": "nginx", "_confirm": "APPROVE"})
        with mock.patch.object(self.app, "approve", side_effect=__import__(
                "bridge.components.approval", fromlist=["ApprovalError"]).ApprovalError("nginx not confirmed; nothing was approved.")):
            response, body = self.request("POST", base + "/approve", {"csrf": csrf, "name_nginx": "x"}, cookie)
        self.assertEqual(response.status, 400)
        self.assertIn("nginx not confirmed", body)
        job = mock.Mock(id="00112233aabbccdd")
        with mock.patch.object(self.app, "start_apply", return_value=job):
            response, _ = self.request("POST", base + "/apply", {"csrf": csrf}, cookie)
        self.assertEqual(response.getheader("Location"), "/jobs/00112233aabbccdd")
        with mock.patch.object(self.app, "start_remote", return_value=job) as remote:
            response, _ = self.request("POST", base + "/resume", {"csrf": csrf}, cookie)
        remote.assert_called_once_with("alice", "resume", self.PLAN_ID)
        self.assertEqual(response.getheader("Location"), "/jobs/00112233aabbccdd")
        response, _ = self.request("POST", base + "/apply", {"csrf": "wrong"}, cookie)
        self.assertEqual(response.status, 403)

    def test_run_page_poll_and_input_parity(self):
        _, cookie = self.login()
        sent = []

        class FakeJob:
            id, kind, plan_id, target, user = "00112233aabbccdd", "apply", self.PLAN_ID, "web1", "alice"

            def view(self, offset=0):
                text = "[sudo] password: <x>\n"[offset:]
                return {"id": self.id, "kind": self.kind, "plan_id": self.plan_id, "target": self.target,
                        "user": self.user, "running": True, "exit_code": None, "offset": 22, "text": text,
                        "summary": None}

            def send(self, line):
                sent.append(line)

        self.app.jobs._jobs[FakeJob.id] = FakeJob()
        for path in (f"/jobs/{FakeJob.id}", f"/jobs/{FakeJob.id}/poll?offset=0", f"/jobs/{FakeJob.id}/poll?offset=9",
                     "/jobs/0000000000000000", "/jobs/0000000000000000/poll?offset=0", f"/jobs/{FakeJob.id}/poll?offset=x"):
            node, node_body = self.request("GET", path, cookie=cookie)
            python, python_body = self.direct(path, cookie)
            self.assertEqual(node.getheader("X-DSSA-Served-By"), "frontend", path)
            if "/poll" in path:
                self.assertEqual((node.status, json.loads(node_body)), (python.status, json.loads(python_body)), path)
            else:
                self.assertEqual((node.status, node_body), (python.status, python_body), path)
        _, page = self.request("GET", f"/jobs/{FakeJob.id}", cookie=cookie)
        csrf = re.search(r'name="csrf" value="([^"]+)"', page).group(1)
        response, body = self.request("POST", f"/jobs/{FakeJob.id}/input", {"csrf": csrf, "line": "s3cret"}, cookie)
        self.assertEqual((response.status, json.loads(body)), (200, {"sent": True}))
        self.assertEqual(sent, ["s3cret"])
        FakeJob.user = "bob"
        response, body = self.request("POST", f"/jobs/{FakeJob.id}/input", {"csrf": csrf, "line": "x"}, cookie)
        self.assertEqual(response.status, 400)
        self.assertIn("Only bob, who started this run, can type into it.", body)
        self.assertNotIn("s3cret", self.config.audit.read_text() if self.config.audit.exists() else "")

    def both(self, path, cookie, fields):
        """POST the same form through Node and straight to the Python pages."""
        node, node_body = self.request("POST", path, fields, cookie)
        python, python_body = self.direct(path, cookie, fields)
        self.assertEqual(node.getheader("X-DSSA-Served-By"), "frontend", path)
        self.assertEqual((node.status, node.getheader("Location"), node_body),
                         (python.status, python.getheader("Location"), python_body), path)
        return node, node_body

    def csrf_of(self, cookie):
        return re.search(r'name="csrf" value="([^"]+)"', self.request("GET", "/servers", cookie=cookie)[1]).group(1)

    def test_add_server_scan_and_refusals_parity(self):
        _, cookie = self.login()
        csrf = self.csrf_of(cookie)
        node, node_body = self.request("GET", "/servers/add", cookie=cookie)
        self.assertEqual(node_body, self.direct("/servers/add", cookie)[1])
        keys = [{"line": "x", "type": "ssh-ed25519", "fingerprint": "SHA256:<fp>"}]
        form = {"csrf": csrf, "name": "web2", "host": "192.0.2.2", "port": "", "user": "root<", "save": "1"}
        with mock.patch("bridge.webui.enrol.scan", return_value=keys) as scan, \
                mock.patch("bridge.webui.servers_view.secrets.token_hex", return_value="feedface00000000"):
            _, body = self.both("/servers/scan", cookie, form)
            self.both("/servers/scan", cookie, {**form, "save": ""})
        self.assertIn("Confirm key and save server", body)
        self.assertEqual(scan.call_args.args, ("192.0.2.2", 22))
        with mock.patch("bridge.webui.enrol.scan") as scan:
            node, body = self.both("/servers/scan", cookie, {**form, "name": "Bad Name"})
            self.assertEqual(node.status, 400)
            node, body = self.both("/servers/scan", cookie, {**form, "name": "web1"})
            self.assertEqual(node.status, 409)
            self.assertIn("The server name web1 is not available.", body)
            self.assertIn('value="192.0.2.2"', body, "non-secret values kept")
            with mock.patch.object(self.app, "check_name_availability", return_value=("owner_pending", 1_800_000_000)):
                _, body = self.both("/servers/scan", cookie, {**form, "name": "tmp9"})
            self.assertIn('<a href="/#pending-cleanup-heading">', body)
            self.both("/servers/scan", cookie, {**form, "port": "notaport"})
        scan.assert_not_called()  # every refusal before any network step

    def test_enrol_end_and_retry_parity(self):
        _, cookie = self.login()
        csrf = self.csrf_of(cookie)
        pending = {"host": "192.0.2.2", "port": 22, "user": "root", "name": "web2", "lab": False, "keys": [],
                   "save": False, "by": "alice", "at": time.time()}
        for save, add in ((False, "add_temporary"), (True, "add_saved")):
            with mock.patch.object(self.app, add, return_value={"target_id": "web2"}) as added:
                # Once through each side: each request pops its own check.
                self.app.pending["p1"] = {**pending, "save": save}
                response, _ = self.request("POST", "/servers/enrol", {"csrf": csrf, "pending": "p1", "password": "pw",
                                                                      "fingerprint": "SHA256:x"}, cookie)
                self.app.pending["p1"] = {**pending, "save": save}
                python, _ = self.direct("/servers/enrol", cookie, {"csrf": csrf, "pending": "p1", "password": "pw",
                                                                   "fingerprint": "SHA256:x"})
            self.assertEqual(response.getheader("Location"), "/servers/web2" if save else "/servers/web2/apps")
            self.assertEqual(response.getheader("Location"), python.getheader("Location"))
            added.assert_called_with("alice", {**pending, "save": save}, "pw", "SHA256:x")
        self.app.pending["old"] = {**pending, "at": time.time() - 3600}
        node, body = self.request("POST", "/servers/enrol", {"csrf": csrf, "pending": "old", "password": "pw", "fingerprint": "x"}, cookie)
        self.app.pending["old"] = {**pending, "at": time.time() - 3600}
        self.assertEqual(body, self.direct("/servers/enrol", cookie, {"csrf": csrf, "pending": "old", "password": "pw", "fingerprint": "x"})[1])
        node, body = self.both("/servers/enrol", cookie, {"csrf": csrf, "pending": "old", "password": "pw", "fingerprint": "x"})
        self.assertEqual(node.status, 400)
        self.assertNotIn("pw<", body)
        from bridge.webui.app import NameTaken
        with mock.patch.object(self.app, "add_saved", side_effect=NameTaken("taken")):
            fields = {"csrf": csrf, "pending": "p2", "password": "pw", "fingerprint": "x"}
            self.app.pending["p2"] = {**pending, "save": True}
            node, body = self.request("POST", "/servers/enrol", fields, cookie)
            self.app.pending["p2"] = {**pending, "save": True}
            python, python_body = self.direct("/servers/enrol", cookie, fields)
        self.assertEqual((node.status, body), (python.status, python_body))
        self.assertEqual(node.status, 409)
        self.assertIn("The server name web2 is not available.", body)
        # End access and cleanup retry: the flash on the next Workspace, through each side.
        for path, method, result in (("/servers/tmp1/end", "end_temporary_result", ("removed", None)),
                                     ("/servers/tmp1/cleanup/retry", "retry_cleanup", ("refused", None)),
                                     ("/servers/tmp1/cleanup/retry", "retry_cleanup", ("pending_present", 1_800_000_000))):
            with mock.patch.object(self.app, method, return_value=result) as called:
                node, _ = self.request("POST", path, {"csrf": csrf, "connection": "tag-1"}, cookie)
                node_page = self.request("GET", "/", cookie=cookie)[1]
                python, _ = self.direct(path, cookie, {"csrf": csrf, "connection": "tag-1"})
                python_page = self.direct("/", cookie)[1]
            self.assertEqual((node.status, node.getheader("Location")), (303, "/"))
            self.assertEqual(node.getheader("Location"), python.getheader("Location"))
            self.assertEqual(node_page, python_page, path)
            self.assertIn('id="flash"', node_page)
            self.assertEqual(called.call_args.args[:2], ("alice", "tmp1"))
        self.assertNotIn("tmp1", node_page.split('id="flash">')[1].split("</p>")[0] if result[0] == "refused" else "")

    def test_package_version_matches_the_release_version(self):
        package = json.loads((ROOT / "frontend/package.json").read_text())
        self.assertEqual(package["version"], (ROOT / "VERSION").read_text().strip())
        self.assertNotIn("dependencies", package, "no npm dependencies")


@unittest.skipUnless(NODE, "Node.js 22 is not installed")
class TestingModeParityTests(FrontendBase):
    """Testing mode: lab servers and draft components, on both sides."""
    TESTING = True
    DRAFT_ONLY = ("cyberpanel",)

    def test_add_form_has_the_lab_box_in_testing(self):
        _, cookie = self.login()
        body = self.request("GET", "/servers/add", cookie=cookie)[1]
        self.assertEqual(body, self.direct("/servers/add", cookie)[1])
        self.assertIn('name="lab"', body)

    def test_drafts_and_lab_parity(self):
        _, cookie = self.login()
        drafts = [a["id"] for a in self.app.catalog() if a["draft"]]
        self.assertTrue(drafts, "testing mode lists draft components")
        for path in (f"/servers/web1/apps?sel={drafts[0]}&app={drafts[0]}", "/servers/web1/apps?sel=git"):
            node_body = self.request("GET", path, cookie=cookie)[1]
            self.assertEqual(node_body, self.direct(path, cookie)[1], path)
        self.assertIn('name="allow_draft"', node_body)
        self.assertIn(" · lab", node_body)


if __name__ == "__main__":
    unittest.main()
