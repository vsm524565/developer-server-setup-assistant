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


@unittest.skipUnless(NODE, "Node.js 22 is not installed")
class FrontendIntegrationTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        patcher = mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(base / "state")})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.config = Config(base / "webui")
        self.app = App(self.config)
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
        self.assertEqual(self.request("GET", "/", cookie=fresh)[0].status, 200, "workspace via the Python page")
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

    def test_package_version_matches_the_release_version(self):
        package = json.loads((ROOT / "frontend/package.json").read_text())
        self.assertEqual(package["version"], (ROOT / "VERSION").read_text().strip())
        self.assertNotIn("dependencies", package, "no npm dependencies")


if __name__ == "__main__":
    unittest.main()
