"""Release mode, the web UI default (owner decision 2026-12-01).

A release does not distinguish lab and live servers: there is no "lab
server" question, no lab marker, no draft component, no Draft chip and no
way to allow a draft. Drafts exist for testing only (serve --testing).
"""

import contextlib
import os
import re
import tempfile
from pathlib import Path
from unittest import mock

from bridge.webui import __main__ as cli
from bridge.webui.version import VERSION, read_version
from tests.backend.test_webui import HttpBase

ROOT = Path(__file__).resolve().parents[2]


class ReleaseBase(HttpBase):
    TESTING = False

    # One server saved with the lab marker while in testing mode, one not.
    TARGETS = [{"target_id": "ubuntu24", "host": "192.0.2.24", "lab": True},
               {"target_id": "prod1", "host": "192.0.2.80", "lab": False}]
    RECORD = {"schema_version": "1.0", "components": {}}

    def setUp(self):
        super().setUp()
        self.config.home.mkdir(parents=True, exist_ok=True)
        self.config.inventory.write_text("{}")
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        patcher = mock.patch.dict(os.environ, {"XDG_STATE_HOME": state.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        for name, value in (("list_targets", self.TARGETS), ("read_record", self.RECORD)):
            patcher = mock.patch(f"bridge.components.run.{name}", return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def csrf(self, cookie):
        _, body = self.request("GET", "/servers/add", cookie=cookie)
        return re.search(r'name="csrf" value="([^"]+)"', body).group(1)


class ReleaseTests(ReleaseBase):

    def test_release_is_the_default(self):
        from bridge.webui.app import Config
        self.assertFalse(Config("/tmp/x").testing)
        self.assertFalse(self.app.lab({"lab": True}), "an old lab marker counts for nothing")

    def test_add_server_has_no_lab_question(self):
        cookie = self.login()
        _, body = self.request("GET", "/servers/add", cookie=cookie)
        self.assertNotIn('name="lab"', body)
        self.assertNotIn("lab server", body)
        self.assertIn('name="save"', body, "the rest of the form is unchanged")

    def test_scan_ignores_a_posted_lab_flag(self):
        cookie = self.login()
        token = self.csrf(cookie)
        with mock.patch("bridge.webui.enrol.scan", return_value=[{"type": "ssh-ed25519", "fingerprint": "SHA256:x"}]):
            response, _ = self.request("POST", "/servers/scan",
                                       f"csrf={token}&name=new1&host=192.0.2.9&port=22&user=dssa&lab=1", cookie)
        self.assertEqual(response.status, 200)
        (pending,) = self.app.pending.values()
        self.assertIs(pending["lab"], False)

    def test_catalog_has_no_draft_only_component_and_no_draft_chip(self):
        ids = {a["id"] for a in self.app.catalog()}
        self.assertNotIn("cyberpanel", ids, "draft only in this fixture (HttpBase.DRAFT_ONLY)")
        self.assertIn("aapanel", ids, "aaPanel has a supported variant")
        self.assertFalse(any(a["draft"] for a in self.app.catalog()))
        cookie = self.login()
        _, body = self.request("GET", "/servers/ubuntu24/apps", cookie=cookie)
        self.assertNotIn('value="cyberpanel"', body)
        self.assertNotIn(">Draft<", body)
        self.assertNotIn("lab servers only", body)
        self.assertNotIn("allow_draft", body)
        self.assertIn('<div id="draft-choice" hidden></div>', body, "empty, for the shared script")
        self.assertNotIn(" · lab", body)

    def test_saved_servers_show_no_lab_marker(self):
        cookie = self.login()
        _, body = self.request("GET", "/servers", cookie=cookie)
        self.assertIn("ubuntu24", body)
        self.assertNotIn("<td>lab</td>", body)
        _, body = self.request("GET", "/batch", cookie=cookie)
        self.assertNotIn("<td>lab</td>", body)
        self.assertNotIn("allow_draft", body)
        self.assertNotIn('value="cyberpanel"', body)

    def test_drafts_are_never_allowed_and_draft_only_components_refused(self):
        cookie = self.login()
        token = self.csrf(cookie)
        with mock.patch("bridge.components.run.make_plan") as make, \
                mock.patch("bridge.components.run.save_plan"):
            response, body = self.request("POST", "/servers/ubuntu24/plan",
                                          f"csrf={token}&component=cyberpanel&operation=install&allow_draft=1",
                                          cookie)
            self.assertEqual(response.status, 400)
            self.assertIn("Unknown application", body)
            response, body = self.request("POST", "/plan",
                                          f"csrf={token}&targets=ubuntu24&components=cyberpanel"
                                          f"&operation=install&allow_draft=1", cookie)
            self.assertEqual(response.status, 400)
            make.return_value = (b"{}", {"plan_id": "p", "runnable": [], "steps": []})
            self.request("POST", "/plan", f"csrf={token}&targets=ubuntu24&components=nginx"
                                          f"&operation=install&allow_draft=1", cookie)
        self.assertTrue(make.call_args_list, "nginx was planned")
        self.assertEqual({c.args[2] for c in make.call_args_list}, {False}, "allow_draft never reaches the planner")

    def test_footer_shows_the_version(self):
        cookie = self.login()
        _, body = self.request("GET", "/", cookie=cookie)
        self.assertIn(f"DSSA {VERSION}</footer>", body)
        _, body = self.request("GET", "/login")
        self.assertIn(f"DSSA {VERSION}</footer>", body)


class VersionTests(ReleaseBase):

    def test_version_file_and_command(self):
        self.assertRegex((ROOT / "VERSION").read_text().strip(), r"^\d+\.\d+\.\d+$")
        self.assertEqual(VERSION, (ROOT / "VERSION").read_text().strip())
        self.assertEqual(read_version(ROOT / "no-such-file"), "unknown")
        with mock.patch("builtins.print") as printed:
            self.assertEqual(cli.main(["version"]), 0)
        printed.assert_called_once_with(VERSION)

    def test_serve_takes_testing_as_an_explicit_flag(self):
        args = cli.argparse.Namespace(master_key=None, testing=True)
        self.assertTrue(cli.config(args).testing)
        self.assertFalse(cli.config(cli.argparse.Namespace(master_key=None)).testing)


class PlanWordingTests(ReleaseBase):

    STEP = {"component": "aapanel", "variant_id": "apt-vendor-installer", "support": "draft",
            "decision": "INSTALL", "action": "REVIEW",
            "reasons": ["Variant apt-vendor-installer is a draft; installation is not yet validated."]}

    def plan(self):
        return {"plan_id": "p", "operation": "install", "package_manager": "apt", "created_at": "t",
                "runnable": [], "target": {"target_id": "ubuntu24", "host_key_sha256": "SHA256:x"},
                "steps": [dict(self.STEP),
                          {"component": "nginx", "variant_id": "apt-os-repository", "support": "supported",
                           "decision": "INSTALL", "action": "INSTALL", "reasons": ["Not installed."]}]}

    def test_release_shows_a_draft_step_as_not_available(self):
        from bridge.webui.app import plan_summary
        html = plan_summary(self.plan(), release=True)
        self.assertNotIn("draft", html.lower())
        self.assertNotIn("apt-vendor-installer", html)
        self.assertIn("Not available for this OS in this release.", html)
        self.assertIn('<tr class="a-blocked"><td>aapanel</td><td>BLOCKED</td>', html)
        self.assertIn("<td>nginx</td><td>INSTALL</td><td>apt-os-repository</td>", html, "others unchanged")

    def test_testing_mode_keeps_the_planner_wording(self):
        from bridge.webui.app import plan_summary
        html = plan_summary(self.plan(), release=False)
        self.assertIn("is a draft; installation is not yet validated", html)
        self.assertIn("<td>REVIEW</td>", html)


class TestingPlanTests(ReleaseBase):
    """[HIGH] review 2026-12-01: a plan made in testing mode with drafts
    allowed must never be approved or applied by a release."""

    PLAN_ID = "11111111-2222-4333-8444-555555555555"
    CHECK = {"issues": [], "passed": True, "verification_only": False, "requires_approval": True}

    def stored_plan(self, allow_draft=True):
        return {"plan_id": self.PLAN_ID, "operation": "install", "package_manager": "apt", "created_at": "t",
                "allow_draft": allow_draft, "runnable": ["aapanel"],
                "target": {"target_id": "ubuntu24", "host_key_sha256": "SHA256:x"},
                "steps": [{"component": "aapanel", "variant_id": "apt-vendor-installer", "support": "draft",
                           "decision": "INSTALL", "action": "INSTALL", "reasons": ["Draft variant allowed."]}]}

    def patched(self, plan):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(mock.patch("bridge.components.run.load_plan", return_value=(b"{}", plan, Path("/x"))))
        stack.enter_context(mock.patch("bridge.webui.app.known_host_fingerprints", return_value=[]))
        stack.enter_context(mock.patch("bridge.webui.app.preflight_plan", return_value=dict(self.CHECK)))
        stack.enter_context(mock.patch.object(self.app, "host_of", return_value="192.0.2.24"))
        stack.enter_context(mock.patch.object(self.app, "access", return_value={}))
        return stack

    def test_release_check_refuses_a_testing_plan(self):
        self.patched(self.stored_plan())
        check = self.app.check(self.PLAN_ID)[4]
        self.assertTrue(check["release_refused"])
        self.assertFalse(check["passed"])
        self.assertIn("made in testing mode and cannot run in this release", check["issues"][-1])

    def test_release_check_accepts_a_plan_without_drafts(self):
        self.patched(self.stored_plan(allow_draft=False))
        check = self.app.check(self.PLAN_ID)[4]
        self.assertNotIn("release_refused", check)
        self.assertTrue(check["passed"])

    def test_testing_mode_keeps_its_draft_plans(self):
        self.app.config.testing = True
        self.patched(self.stored_plan())
        self.assertNotIn("release_refused", self.app.check(self.PLAN_ID)[4])

    def test_approve_and_apply_are_refused(self):
        from bridge.webui.app import ApprovalError
        self.patched(self.stored_plan())
        action = mock.Mock(host=None, access={}, target="ubuntu24", inventory=None)
        with mock.patch.object(self.app, "bound_action", return_value=contextlib.nullcontext(action)), \
                mock.patch("bridge.webui.app.approve_plan") as approve, \
                mock.patch("bridge.components.run.check_login") as login:
            with self.assertRaisesRegex(ApprovalError, "testing mode"):
                self.app.approve("alice", self.PLAN_ID, {"aapanel": "aapanel", "_confirm": "APPROVE"})
            with self.assertRaisesRegex(ApprovalError, "Apply refused: .*testing mode"):
                self.app.start_apply("alice", self.PLAN_ID)
        approve.assert_not_called()
        login.assert_not_called()

    def test_plan_page_offers_no_controls(self):
        self.patched(self.stored_plan())
        with mock.patch.object(self.app, "may_see", return_value=True), \
                mock.patch.object(self.app, "historical", return_value=False), \
                mock.patch("bridge.webui.app.already_run_summary", return_value=None):
            cookie = self.login()
            _, body = self.request("GET", f"/plans/{self.PLAN_ID}", cookie=cookie)
        self.assertIn("cannot run in this release", body)
        for control in ("/approve", "/apply", "Approve plan", "Run verification", "lab servers only"):
            self.assertNotIn(control, body)
        self.assertNotIn("draft", body.lower())

    def test_batch_page_offers_no_controls(self):
        self.app.batches["0123456789abcdef"] = {"plans": [self.PLAN_ID], "user": "alice", "jobs": [], "state": "planned"}
        self.patched(self.stored_plan())
        cookie = self.login()
        _, body = self.request("GET", "/batches/0123456789abcdef", cookie=cookie)
        self.assertIn("cannot run in this release", body)
        self.assertNotIn("Approve batch", body)
        self.assertNotIn("lab servers only", body)


class ColumnTests(ReleaseBase):
    """[MEDIUM] review 2026-12-01: no empty lab/Kind column in a release."""

    def test_no_kind_column_in_release(self):
        cookie = self.login()
        _, body = self.request("GET", "/servers", cookie=cookie)
        self.assertNotIn(">Kind</th>", body)
        self.assertIn('<tr><th scope="col">Server</th><th scope="col">Host</th><th scope="col">Open</th></tr>', body)
        _, body = self.request("GET", "/batch", cookie=cookie)
        self.assertIn("<tr><th>Server</th><th>Host</th><th>Plan</th></tr>", body)

    def test_testing_mode_keeps_the_kind_column(self):
        self.app.config.testing = True
        cookie = self.login()
        _, body = self.request("GET", "/servers", cookie=cookie)
        self.assertIn(">Kind</th>", body)
        self.assertIn("<td>lab</td>", body)
