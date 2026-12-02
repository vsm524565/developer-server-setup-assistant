"""Removing a saved server in the web UI (2026-12-02).

Typed-name confirmation; the inventory entry and its pinned host keys go
(unless another saved server shares the address); refused while a run or
action uses it and for temporary connections; its plans and reports stay
readable, read-only; saving a server again under the name ends that.
"""

import json
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from bridge.webui.app import App
from tests.backend import test_webui as webui  # a module: its tests are not collected here
from tests.backend.test_webui import HttpBase

PID = "88888888-2222-4333-8444-555555555555"


class RemovalBase(HttpBase):

    def setUp(self):
        super().setUp()
        # Never the operator's own ~/.ssh/known_hosts (2026-12-02: an earlier
        # version of this test overwrote it): a private file for this test.
        self.config.known_hosts = Path(self.tmp.name) / "known_hosts"
        real = Path.home() / ".ssh/known_hosts"
        assert self.config.known_hosts.resolve() != real.resolve()
        self.config.home.mkdir(parents=True, exist_ok=True)
        self.servers = [{"target_id": "web1", "host": "203.0.113.10", "ssh_user": "root", "ssh_port": 22},
                        {"target_id": "web2", "host": "203.0.113.20", "ssh_user": "root", "ssh_port": 22}]
        self.write_inventory()
        patcher = mock.patch("bridge.components.run.list_targets", side_effect=lambda inventory: [
            {"target_id": s["target_id"], "host": s["host"]}
            for s in json.loads(Path(inventory).read_text())["servers"]])
        patcher.start()
        self.addCleanup(patcher.stop)
        self.known = self.config.known_hosts
        self.known.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(Path(self.tmp.name) / "k")],
                       capture_output=True, check=True)
        public = (Path(self.tmp.name) / "k.pub").read_text().split()[:2]
        self.known.write_text(f"203.0.113.10 {' '.join(public)}\n203.0.113.20 {' '.join(public)}\n")
        self.app.jobs = webui.FakeJobs()

    def write_inventory(self):
        self.config.inventory.write_text(json.dumps({"schema_version": "1.0", "servers": self.servers}))

    def saved(self):
        return [s["target_id"] for s in json.loads(self.config.inventory.read_text())["servers"]]


class RemoveSavedServerTests(RemovalBase):

    def test_typed_confirmation_is_required(self):
        for typed in ("", "web", "web2", " WEB1 "):
            with self.subTest(typed=typed):
                with self.assertRaisesRegex(Exception, "Type web1 to confirm"):
                    self.app.remove_saved("alice", "web1", typed)
        self.assertEqual(self.saved(), ["web1", "web2"], "nothing removed")

    def test_removal_forgets_the_entry_and_its_pinned_key(self):
        entry = self.app.remove_saved("alice", "web1", " web1 ")
        self.assertEqual(entry["host"], "203.0.113.10")
        self.assertEqual(self.saved(), ["web2"])
        known = self.known.read_text()
        self.assertNotIn("203.0.113.10", known)
        self.assertIn("203.0.113.20", known, "other servers' keys stay")
        self.assertFalse(Path(f"{self.known}.old").exists())
        self.assertEqual([t["target_id"] for t in self.app.targets()], ["web2"])
        removed = json.loads((self.config.home / "removed-servers.json").read_text())
        self.assertEqual((removed["web1"]["by"], removed["web1"]["host"]), ("alice", "203.0.113.10"))
        audit = [json.loads(line) for line in self.config.audit.read_text().splitlines()]
        self.assertEqual([a["target"] for a in audit if a["action"] == "server_removed"], ["web1"])

    def test_a_shared_address_keeps_its_pinned_key(self):
        self.servers.append({"target_id": "web1b", "host": "203.0.113.10", "ssh_user": "root", "ssh_port": 22})
        self.write_inventory()
        self.app.remove_saved("alice", "web1", "web1")
        self.assertIn("203.0.113.10", self.known.read_text())

    def test_refused_while_a_run_or_action_uses_it_or_for_a_temporary_connection(self):
        self.app.jobs.started.append(SimpleNamespace(target="web1", finished=None))
        self.app.jobs.recent = lambda limit=20: list(self.app.jobs.started)
        with self.assertRaisesRegex(Exception, "A run is in progress on web1"):
            self.app.remove_saved("alice", "web1", "web1")
        self.app.jobs.started.clear()
        self.app.actions["web1"] = 1
        with self.assertRaisesRegex(Exception, "A run is in progress on web1"):
            self.app.remove_saved("alice", "web1", "web1")
        self.app.actions.clear()
        self.app.temporary["tmp1"] = {"target_id": "tmp1", "owner": "alice", "tag": "t", "host": "h",
                                      "expires": time.time() + 3600}
        with self.assertRaisesRegex(Exception, "temporary connection"):
            self.app.remove_saved("alice", "tmp1", "tmp1")
        with self.assertRaises(KeyError):
            self.app.remove_saved("alice", "nosuch", "nosuch")
        self.assertEqual(self.saved(), ["web1", "web2"])

    def test_plans_of_a_removed_server_stay_readable_read_only(self):
        from bridge.webui import report_view
        plan = {"plan_id": PID, "target": {"target_id": "web1", "host_key_sha256": "SHA256:x"},
                "operation": "install", "package_manager": "apt", "created_at": "t", "runnable": ["git"],
                "steps": [{"component": "git", "action": "INSTALL", "variant_id": "v", "reasons": []}]}
        self.app.remove_saved("alice", "web1", "web1")
        self.assertTrue(self.app.may_see("bob", "web1", plan_id=PID), "shared, as before the removal")
        self.assertTrue(self.app.historical(PID, "web1"))
        with mock.patch("bridge.components.run.load_plan", return_value=(b"{}", plan, Path("/x"))), \
                mock.patch.object(App, "check", side_effect=AssertionError("no SSH for a removed server")):
            view = report_view.get_view(self.app, "alice", PID)
        self.assertTrue(view["historical"])
        self.assertTrue(view["removed_server"])

    def test_saving_the_name_again_ends_the_removal(self):
        self.app.remove_saved("alice", "web1", "web1")
        self.assertTrue(self.app.removed_server("web1"))

        def enrol(name, host, *args, **kwargs):
            self.servers = [s for s in self.servers if s["target_id"] != "web1"] + [
                {"target_id": name, "host": host, "ssh_user": "root", "ssh_port": 22}]
            self.write_inventory()
            return {"target_id": name, "host": host}

        pending = {"name": "web1", "host": "203.0.113.11", "port": 22, "user": "root", "keys": [], "lab": False}
        with mock.patch("bridge.webui.enrol.enrol", side_effect=enrol):
            self.app.add_saved("alice", pending, "pw", "SHA256:f")
        self.assertFalse(self.app.removed_server("web1"))
        self.assertNotIn("web1", json.loads((self.config.home / "removed-servers.json").read_text()))

    def test_the_api_removes_with_confirmation(self):
        import threading
        from bridge.webui.api import open_socket
        from tests.backend import test_webui_api as apitests
        path = str(Path(self.tmp.name) / "api.sock")
        server = open_socket(self.app, path)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def call(method, url, body=None, token=None, csrf=None):
            conn = apitests.UnixConnection(path)
            headers = {"Content-Type": "application/json"}
            if token:
                headers["Authorization"] = f"Bearer {token}"
            if csrf:
                headers["X-DSSA-CSRF"] = csrf
            conn.request(method, url, body=json.dumps(body).encode() if body is not None else None, headers=headers)
            response = conn.getresponse()
            value = json.loads(response.read() or b"null")
            conn.close()
            return response.status, value

        _, login = call("POST", "/api/login", {"user": "alice", "password": "correct horse battery"})
        token, csrf = login["token"], login["csrf"]
        status, value = call("POST", "/api/servers/web1/remove", {"confirm": "nope"}, token, csrf)
        self.assertEqual((status, value["error"]), (400, "refused"))
        self.assertEqual(call("POST", "/api/servers/web1/remove", {"confirm": "web1"}, token)[0], 403, "CSRF")
        self.assertEqual(call("POST", "/api/servers/web1/remove", {"confirm": "web1"}, token, csrf), (200, {}))
        self.assertEqual(self.saved(), ["web2"])
        self.assertEqual(call("POST", "/api/servers/web1/remove", {"confirm": "web1"}, token, csrf)[0], 404)
