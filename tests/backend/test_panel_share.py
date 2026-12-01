"""Panel credentials through the DSSA report (2026-12-01): the verified login
on the saved report, the password through an owner-only Secret Share link
with a 24-hour expiry and at most 10 reveals, on saved servers and temporary
connections, and the owner's recovery when the link failed or expired (the
stored password is shared again, never rotated).

The Secret Share service is the local HTTPS fixture of test_secret_share
(its create/status/redeem contract); no live service is contacted.
"""

import contextlib
import json
import time
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from bridge.webui import secret_share
from bridge.webui.app import App
from bridge.webui.secret_share import ShareStore
from tests.backend.test_journal_rollback import PLAN_A
from tests.backend.test_secret_share import PASSWORD, StoreBase, open_v1
from tests.backend import test_webui as webui  # a module, so its test classes are not collected here
from tests.backend.test_webui import FakeJobs, HttpBase

OWNER, OTHER = "alice", "bob"
CYBER_ACCESS = {"scheme": "https", "port": 8090, "path": "/", "username": "admin"}
DAY_MS = 86_400_000


class ShareStoreTests(StoreBase):

    def ready(self, owner=OWNER, connection=None, panel="cyberpanel"):
        public = self.store.prepare(PLAN_A, owner, connection, "web1", panel)
        self.assertEqual(self.store.complete(PLAN_A, self.sealed(public)), "ready")
        return self.record()

    def test_each_link_asks_for_24_hours_and_10_reveals(self):
        before = time.time() * 1000
        record = self.ready()
        self.assertEqual(self.fixture.creates[-1]["ttl"], 86400)
        self.assertEqual(self.fixture.creates[-1]["revealLimit"], 10)
        self.assertEqual((record["ttl"], record["reveal_limit"]), (86400, 10))
        self.assertLessEqual(abs(record["expires_at"] - (before + DAY_MS)), 60_000)
        self.assertEqual((record["panel"], record["connection"], record["owner"]), ("cyberpanel", None, OWNER),
                         "a saved server: no temporary connection")

    def test_status_reads_the_record_and_the_clock(self):
        record = self.ready()
        self.assertEqual(ShareStore.status(record), "ready")
        self.assertEqual(ShareStore.status(record, record["expires_at"]), "expired")
        self.assertEqual(ShareStore.status({**record, "link": "https://evil.example/#x"}), "failed")
        self.assertEqual(ShareStore.status({**record, "expires_at": 1}), "failed")
        self.assertEqual(ShareStore.status({"state": "failed"}), "failed")
        self.assertEqual(ShareStore.status({"state": "creating"}), "pending")
        self.assertIsNone(ShareStore.status(None))

    def test_a_failed_share_is_renewed_with_a_new_key_and_the_same_password(self):
        public = self.store.prepare(PLAN_A, OWNER, None, "web1", "cyberpanel")
        self.assertEqual(self.store.complete(PLAN_A, b"tampered"), "failed")
        renewed = self.store.renew(PLAN_A, OWNER)
        self.assertTrue(renewed.read_text().startswith("-----BEGIN PUBLIC KEY-----"))
        self.assertNotEqual(renewed.read_bytes(), b"", "a fresh one-use key")
        record = self.record()
        self.assertEqual((record["state"], record["generation"]), ("pending", 2))
        self.assertEqual(record["history"][0]["state"], "failed")
        self.assertEqual(record["history"][0]["reason"], "decrypt")
        self.assertEqual(self.store.complete(PLAN_A, self.sealed(renewed)), "ready")
        link = self.record()["link"]
        self.assertEqual(open_v1(self.fixture.redeem(link), link.rsplit(".", 1)[1]), PASSWORD)
        self.assertIsNotNone(public)

    def test_only_the_owner_renews_and_never_while_a_link_is_being_made(self):
        self.store.prepare(PLAN_A, OWNER, None, "web1", "cyberpanel")
        with self.assertRaisesRegex(ValueError, "Only the user who installed the panel"):
            self.store.renew(PLAN_A, OTHER)
        with self.assertRaisesRegex(ValueError, "being made"):
            self.store.renew(PLAN_A, OWNER)

    def test_a_working_link_is_never_replaced_and_only_its_id_is_sent(self):
        record = self.ready()
        with self.assertRaisesRegex(ValueError, "still works"):
            self.store.renew(PLAN_A, OWNER, still_available=self.store.still_available)
        share_id, material = record["link"].split("#v1.", 1)[1].split(".")
        self.assertEqual(self.fixture.statuses, [{"id": share_id}])
        self.assertNotIn(material, json.dumps(self.fixture.statuses), "the key never leaves this machine")
        self.assertEqual(self.record()["link"], record["link"], "unchanged")

    def test_a_used_up_link_is_renewed_and_history_keeps_no_link(self):
        record = self.ready()
        for _ in range(10):
            self.fixture.redeem(record["link"])
            self.fixture.secrets[record["link"].split("#v1.", 1)[1].split(".")[0]]["revealLimit"] -= 1
        self.store.renew(PLAN_A, OWNER, still_available=self.store.still_available)
        renewed = self.record()
        self.assertEqual(renewed["state"], "pending")
        self.assertNotIn("link", renewed)
        self.assertNotIn(record["link"], json.dumps(renewed))
        self.assertNotIn(record["revoke_token"], json.dumps(renewed))
        self.assertEqual(renewed["history"][0]["state"], "ready")

    def test_an_expired_link_is_renewed_without_asking_the_service(self):
        record = self.ready()
        asked = mock.Mock(return_value=True)
        self.store.renew(PLAN_A, OWNER, still_available=asked, now_ms=record["expires_at"] + 1)
        asked.assert_not_called()
        self.assertEqual(self.record()["history"][0]["state"], "expired")

    def test_an_unreachable_service_counts_as_still_working(self):
        self.ready()
        unreachable = self.make_store(url="https://127.0.0.1:9")
        self.assertIsNone(unreachable.remote_state(self.record()))
        with self.assertRaisesRegex(ValueError, "still works"):
            unreachable.renew(PLAN_A, OWNER, still_available=unreachable.still_available)


class PanelReportTests(HttpBase):
    """The saved report of a run on a saved server (web1), for its owner."""

    PID = "44444444-2222-4333-8444-555555555555"
    APID = webui.TemporaryServerTests.APID
    LINK = "https://secret.vivekshyamm.com/#v1." + "I" * 43 + "." + "K" * 43
    # The apply-binding helpers of the temporary-server tests, reused as is.
    action_setup = webui.TemporaryServerTests.action_setup
    patches = webui.TemporaryServerTests.patches
    sign_in = webui.LegacyPlanTests.sign_in

    def setUp(self):
        super().setUp()
        self.app.users.add(OTHER, "another long password")
        self.config.home.mkdir(parents=True, exist_ok=True)
        self.config.inventory.write_text("{}")  # list_targets is mocked below
        patcher = mock.patch("bridge.components.run.list_targets",
                             return_value=[{"target_id": "web1", "host": "192.0.2.10"}])
        patcher.start()
        self.addCleanup(patcher.stop)
        # The host keys this machine has pinned, per server (ssh-keygen -F).
        self.pins = {"web1": {"SHA256:x"}}
        for method in ("pinned_keys", "listed_keys"):  # authorizing (ssh-keygen) and listing (Python) reads
            patcher = mock.patch.object(App, method, side_effect=lambda target: self.pins.get(target, set()))
            patcher.start()
            self.addCleanup(patcher.stop)
        self.plan = {"plan_id": self.PID, "target": {"target_id": "web1", "host_key_sha256": "SHA256:x"},
                     "operation": "install", "package_manager": "apt", "created_at": "t",
                     "runnable": ["cyberpanel"],
                     "steps": [{"component": "cyberpanel", "action": "INSTALL", "variant_id": "apt-vendor-installer",
                                "reasons": ["Not installed."]}]}

    def save(self, access=CYBER_ACCESS):
        runs = Path(__import__("os").environ["XDG_STATE_HOME"]) / "developer-server-setup-assistant/runs" / self.PID
        runs.mkdir(parents=True, exist_ok=True)
        entry = {"component": "cyberpanel", "outcome": "installed", "access": access,
                 "password": "SyntheticPanelSecret1"}
        (runs / "summary.json").write_text(json.dumps({"status": "completed", "results": [entry]}))

    def share(self, **fields):
        folder = self.app.shares.root / self.PID
        folder.mkdir(parents=True, exist_ok=True)
        record = {"plan_id": self.PID, "owner": OWNER, "connection": None, "target": "web1", "panel": "cyberpanel",
                  **fields}
        (folder / "record.json").write_text(json.dumps(record))

    @contextlib.contextmanager
    def page(self):
        check = {"passed": True, "verification_only": False, "issues": []}
        with mock.patch("bridge.components.run.load_plan", return_value=(b"{}", self.plan, Path("/x"))), \
                mock.patch.object(App, "check", return_value=(b"{}", self.plan, Path("/x"), set(), check)):
            yield

    def read(self, cookie):
        with self.page():
            return self.request("GET", f"/plans/{self.PID}", cookie=cookie)

    def future(self):
        return int(time.time() * 1000) + DAY_MS // 2

    def test_the_owner_sees_the_login_the_link_its_expiry_and_reveal_limit(self):
        self.save()
        self.share(state="ready", link=self.LINK, expires_at=self.future(), revoke_token="R" * 43)
        response, body = self.read(self.login())
        self.assertEqual(response.status, 200)
        self.assertIn("<h3>CyberPanel login</h3>", body)
        self.assertIn("<code>https://192.0.2.10:8090/</code>", body)
        self.assertIn("<dt>Username</dt><dd><code>admin</code></dd>", body)
        self.assertIn(f'value="{self.LINK}"', body)
        self.assertIn("<dt>Expires</dt>", body)
        self.assertIn("<dt>Reveal limit</dt><dd>10 reveals</dd>", body)
        self.assertIn("/root/.dssa/cyberpanel-password", body)
        self.assertIn(f'action="/plans/{self.PID}/share"', body, "the owner can replace a link that stopped")
        self.assertIn('<option value="saved:web1">web1 (saved server)</option>', body)
        self.assertNotIn("SyntheticPanelSecret1", body)
        self.assertNotIn("R" * 43, body)

    def test_another_user_sees_the_login_but_no_link_and_cannot_renew(self):
        self.save()
        self.share(state="ready", link=self.LINK, expires_at=self.future())
        bob = self.sign_in(OTHER, "another long password")
        response, body = self.read(bob)
        self.assertEqual(response.status, 200)
        self.assertIn("<h3>CyberPanel login</h3>", body)
        self.assertNotIn("K" * 43, body)
        self.assertNotIn("/share", body)
        token = __import__("re").search(r'name="csrf" value="([^"]+)"', body).group(1)
        with self.page():
            response, body = self.request("POST", f"/plans/{self.PID}/share", f"csrf={token}&connection=saved:web1", bob)
        self.assertEqual(response.status, 400)
        self.assertIn("Only the user who installed the panel can make a new password link.", body)

    def test_an_expired_or_failed_link_shows_its_status_and_the_recovery(self):
        self.save()
        cookie = self.login()
        for fields, text in (({"state": "ready", "link": self.LINK, "expires_at": int(time.time() * 1000) - 1000},
                              "The password link expired on "),
                             ({"state": "failed", "reason": "network"}, "could not be reached")):
            with self.subTest(text=text):
                self.share(**fields)
                response, body = self.read(cookie)
                self.assertIn(text, body)
                self.assertNotIn(self.LINK, body)
                self.assertIn(f'action="/plans/{self.PID}/share"', body)
                self.assertIn("It does not change the panel password.", body)

    def test_without_an_eligible_connection_the_owner_is_told_to_connect_again(self):
        self.save()
        self.share(state="failed", reason="network")
        self.pins = {"web1": {"SHA256:another"}}  # pinned key is not the plan's: not offered
        _, body = self.read(self.login())
        self.assertNotIn(f'action="/plans/{self.PID}/share"', body)
        self.assertIn("connect to this server again", body)

    def test_a_login_that_is_not_exactly_cyberpanels_is_not_shown(self):
        for access in ({**CYBER_ACCESS, "port": 8443}, {**CYBER_ACCESS, "username": "root"},
                       {**CYBER_ACCESS, "scheme": "http"}, None):
            with self.subTest(access=access):
                self.save(access)
                _, body = self.read(self.login())
                self.assertNotIn("CyberPanel login", body)

    def test_a_saved_server_apply_prepares_the_owners_key_for_either_panel(self):
        for panel in ("cyberpanel", "aapanel"):
            with self.subTest(panel=panel):
                pid = self.PID.replace("4444", "5555" if panel == "aapanel" else "6666", 1)
                action = SimpleNamespace(tag=None, target="web1", env={"A": "1"})
                env = self.app.share_env(OWNER, pid, {"runnable": [panel]}, action)
                self.assertTrue(Path(env["DSSA_SHARE_PUBKEY_FILE"]).is_file())
                record = self.app.shares.for_owner(pid, OWNER)
                self.assertEqual((record["panel"], record["connection"], record["state"]), (panel, None, "pending"))
                self.assertIsNone(self.app.shares.for_owner(pid, OTHER))

    def test_apply_on_a_saved_server_makes_the_link_when_the_run_finishes(self):
        stack, plan = self.action_setup(target="web1", bind=False)
        plan["runnable"] = ["cyberpanel"]
        self.login()
        with stack, mock.patch.object(App, "targets", return_value=[{"target_id": "web1", "host": "192.0.2.10"}]):
            self.patches(stack, plan)
            job = self.app.start_apply(OWNER, self.APID)
        self.assertIn("DSSA_SHARE_PUBKEY_FILE", job.env)
        with mock.patch.object(self.app, "start_share") as start_share:
            job.on_finish(SimpleNamespace(code=0, outcome=None))
        start_share.assert_called_once()
        self.assertEqual(start_share.call_args.args[:3], (OWNER, self.APID, "web1"))

    def test_the_owner_renews_through_a_share_run_that_reads_the_stored_password(self):
        self.share(state="failed", reason="timeout")
        self.app.jobs = FakeJobs()
        with self.page(), mock.patch.object(App, "targets",
                                            return_value=[{"target_id": "web1", "host": "192.0.2.10"}]):
            job = self.app.start_reshare(OWNER, self.PID, "saved:web1")
        self.assertEqual(job.kind, "share")
        self.assertEqual(job.argv[2:], ["share", "web1", self.PID, "SHA256:x"])
        self.assertTrue(Path(job.env["DSSA_SHARE_PUBKEY_FILE"]).read_text().startswith("-----BEGIN PUBLIC KEY"))
        record = self.app.shares.for_owner(self.PID, OWNER)
        self.assertEqual((record["state"], record["generation"]), ("pending", 2))
        audit = [json.loads(line) for line in self.config.audit.read_text().splitlines()]
        renew = [a for a in audit if a.get("action") == "secret_share_renew"]
        self.assertEqual([a["plan_id"] for a in renew], [self.PID])
        self.assertNotIn("link", json.dumps(renew))

    def test_a_working_link_is_not_renewed(self):
        self.share(state="ready", link=self.LINK, expires_at=self.future())
        self.app.jobs = FakeJobs()
        with self.page(), mock.patch.object(App, "targets", return_value=[{"target_id": "web1", "host": "h"}]), \
                mock.patch.object(self.app.shares, "remote_state", return_value="available"):
            with self.assertRaisesRegex(Exception, "still works"):
                self.app.start_reshare(OWNER, self.PID, "saved:web1")
        self.assertEqual(self.app.jobs.started, [])

    def test_nothing_secret_reaches_the_audit_log(self):
        self.save()
        self.share(state="ready", link=self.LINK, expires_at=self.future())
        self.read(self.login())
        audit = self.config.audit.read_text()
        for secret in (self.LINK, "K" * 43, "SyntheticPanelSecret1"):
            self.assertNotIn(secret, audit)


class ServiceConstantsTests(StoreBase):

    def test_the_service_and_limits(self):
        self.assertEqual(secret_share.SERVICE, "https://secret.vivekshyamm.com")
        self.assertEqual((secret_share.TTL, secret_share.REVEAL_LIMIT), (86400, 10))
        self.assertEqual(secret_share.PRIVATE_FILE, "panel-secret.enc")
