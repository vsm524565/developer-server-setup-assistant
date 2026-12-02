"""Owner-authorized recovery of a panel password link (Codex decision,
2026-12-01).

After a successful Apply on a temporary connection that access ends, so the
owner makes a new link through a connection chosen now: a saved server or
one of the owner's own live temporary connections whose pinned host key is
the plan's. The original plan keeps its owner and binding. The connection's
ownership, validity and pinning are checked again right before the share run
starts, and the connection is held against cleanup until the run ends.

Also: failures after a renewal leave no usable key; a restart retires links
left pending or half made, unless another controller shares the folder; a
share run is only its starter's in every view (pages and API).
"""

import http.client
import json
import re
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from bridge.webui.api import open_socket
from bridge.webui.app import TEMP_MARGIN, App
from bridge.webui.jobs import JobStartError
from bridge.webui.secret_share import ShareStore
from tests.backend import test_webui_api as apitests  # a module: its tests are not collected here
from tests.backend.test_webui import HttpBase

PID = "77777777-2222-4333-8444-555555555555"
OLD_TAG = "dssa-temp-" + "c" * 16
NEW_TAG = "dssa-temp-" + "9" * 16
BOB_TAG = "dssa-temp-" + "b" * 16
KEY = "SHA256:panelhost"
PASSWORD = "another long password"


class RunningJobs:
    """Started jobs stay running (they hold their server); start can fail."""

    def __init__(self):
        self.started, self.fail = [], None

    def start(self, job):
        if self.fail:
            raise self.fail
        self.started.append(job)
        return job

    def recent(self, limit=20):
        return list(self.started)

    def get(self, job_id):
        return next((j for j in self.started if j.id == job_id), None)


class RecoveryBase(HttpBase):

    def setUp(self):
        super().setUp()
        self.app.users.add("bob", PASSWORD)
        self.config.home.mkdir(parents=True, exist_ok=True)
        self.config.inventory.write_text("{}")
        for name, value in (("list_targets", []),):
            patcher = mock.patch(f"bridge.components.run.{name}", return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.plan = {"plan_id": PID, "target": {"target_id": "tmp1", "host_key_sha256": KEY},
                     "operation": "install", "package_manager": "apt", "created_at": "t", "runnable": ["aapanel"],
                     "steps": [{"component": "aapanel", "action": "INSTALL", "variant_id": "x", "reasons": []}]}
        patcher = mock.patch("bridge.components.run.load_plan", return_value=(b"{}", self.plan, Path("/x")))
        patcher.start()
        self.addCleanup(patcher.stop)
        # Made on alice's earlier connection, which ended after the Apply.
        self.app.plan_owners[PID] = {"owner": "alice", "connection": OLD_TAG, "target": "tmp1"}
        # alice's new connection to the same server, under another name.
        self.app.temporary["tmp9"] = self.meta("tmp9", "alice", NEW_TAG)
        self.pins = {"tmp9": {KEY}}
        for method in ("pinned_keys", "listed_keys"):  # authorizing (ssh-keygen) and listing (Python) reads
            patcher = mock.patch.object(App, method, side_effect=lambda target: self.pins.get(target, set()))
            patcher.start()
            self.addCleanup(patcher.stop)
        self.app.jobs = RunningJobs()
        self.record(state="failed", reason="network")

    @staticmethod
    def meta(target, owner, tag, expires_in=3600):
        return {"target_id": target, "owner": owner, "tag": tag, "host": "203.0.113.9",
                "expires": time.time() + expires_in, "entry": {"target_id": target}}

    def record(self, **fields):
        folder = self.app.shares.root / PID
        folder.mkdir(parents=True, exist_ok=True)
        record = {"plan_id": PID, "owner": "alice", "connection": OLD_TAG, "target": "tmp1", "panel": "aapanel",
                  **fields}
        (folder / "record.json").write_text(json.dumps(record))

    def stored(self):
        return json.loads((self.app.shares.root / PID / "record.json").read_text())

    def keys_left(self):
        return sorted(p.name for p in (self.app.shares.root / PID).glob("*.pem"))


class OwnerRecoveryTests(RecoveryBase):

    def test_the_owner_renews_through_a_new_connection_without_rebinding_the_plan(self):
        before = dict(self.app.plan_owners[PID])
        job = self.app.start_reshare("alice", PID, f"temp:{NEW_TAG}")
        self.assertEqual(job.argv[2:], ["share", "tmp9", PID, KEY], "the plan's pinned host key")
        self.assertTrue(job.env["DSSA_INVENTORY_FILE"].endswith("temporary/tmp9/inventory.json"))
        self.assertTrue(job.env["DSSA_KNOWN_HOSTS"].endswith("temporary/tmp9/known_hosts"))
        self.assertEqual(self.app.plan_owners[PID], before, "the original plan is not rebound")
        record = self.stored()
        self.assertEqual((record["owner"], record["connection"], record["state"], record["generation"]),
                         ("alice", NEW_TAG, "pending", 2))
        self.assertEqual(self.app.actions, {}, "the action count is released once the run holds the server")
        self.assertEqual(self.app._claim_active("tmp9", NEW_TAG, "alice")[0], "busy",
                         "the running share run holds the connection against cleanup")
        self.assertTrue(self.app.may_see_job("alice", job))
        self.assertFalse(self.app.may_see_job("bob", job))

    def test_the_connection_is_held_from_choice_to_start(self):
        seen = []
        real = self.app.shares.renew

        def renew(*args, **kwargs):
            seen.append((dict(self.app.actions), self.app._claim_active("tmp9", NEW_TAG, "alice")[0]))
            return real(*args, **kwargs)

        with mock.patch.object(self.app.shares, "renew", side_effect=renew):
            self.app.start_reshare("alice", PID, f"temp:{NEW_TAG}")
        self.assertEqual(seen, [({"tmp9": 1}, "busy")])

    def test_offered_connections_are_the_owners_valid_and_pinned_ones(self):
        self.app.temporary["tmpb"] = self.meta("tmpb", "bob", BOB_TAG)           # another user's
        self.app.temporary["tmpx"] = self.meta("tmpx", "alice", "dssa-temp-" + "x" * 16, TEMP_MARGIN - 60)
        self.app.temporary["tmpk"] = self.meta("tmpk", "alice", "dssa-temp-" + "k" * 16)  # another server's key
        self.pins.update({"tmpb": {KEY}, "tmpx": {KEY}, "tmpk": {"SHA256:other"}})
        offered = [c["id"] for c in self.app.share_connections("alice", self.plan)]
        self.assertEqual(offered, [f"temp:{NEW_TAG}"])

    def test_a_wrong_user_is_refused(self):
        self.app.temporary["tmpb"] = self.meta("tmpb", "bob", BOB_TAG)
        self.pins["tmpb"] = {KEY}
        for connection in (f"temp:{BOB_TAG}", f"temp:{NEW_TAG}"):
            with self.subTest(connection=connection):
                with self.assertRaisesRegex(Exception, "Only the user who installed the panel"):
                    self.app.start_reshare("bob", PID, connection)
        with self.assertRaisesRegex(Exception, "Choose one of your current connections"):
            self.app.start_reshare("alice", PID, f"temp:{BOB_TAG}")  # bob's connection
        self.assertEqual(self.app.jobs.started, [])
        self.assertEqual(self.stored()["state"], "failed", "unchanged")

    def test_a_wrong_host_key_is_refused(self):
        self.pins["tmp9"] = {"SHA256:someone-else"}
        with self.assertRaisesRegex(Exception, "Choose one of your current connections"):
            self.app.start_reshare("alice", PID, f"temp:{NEW_TAG}")
        self.assertEqual((self.app.jobs.started, self.stored()["state"]), ([], "failed"))

    def test_an_expired_or_ending_connection_is_refused(self):
        for change in ({"expires": time.time() + TEMP_MARGIN - 30}, {"ending": True}):
            with self.subTest(change=change):
                self.app.temporary["tmp9"] = {**self.meta("tmp9", "alice", NEW_TAG), **change}
                with self.assertRaisesRegex(Exception, "Choose one of your current connections"):
                    self.app.start_reshare("alice", PID, f"temp:{NEW_TAG}")
        self.assertEqual(self.app.jobs.started, [])

    def test_a_saved_server_with_the_plans_key_is_offered(self):
        with mock.patch("bridge.components.run.list_targets", return_value=[{"target_id": "web1", "host": "h"}]):
            self.pins["web1"] = {KEY}
            job = self.app.start_reshare("alice", PID, "saved:web1")
        self.assertEqual(job.argv[2:5], ["share", "web1", PID])
        self.assertEqual(self.stored()["connection"], None)


class FailureAfterRenewalTests(RecoveryBase):

    def assert_no_usable_key(self, reason="not_started"):
        record = self.stored()
        self.assertEqual((record["state"], record["reason"]), ("failed", reason))
        self.assertEqual(self.keys_left(), [], "no key that could open a late envelope")
        self.assertEqual(self.app.actions, {}, "the connection is released")

    def test_the_connection_changing_after_renewal_starts_nothing(self):
        real = self.app.shares.renew

        def renew_then_replace(*args, **kwargs):
            public = real(*args, **kwargs)
            self.app.temporary["tmp9"] = self.meta("tmp9", "alice", "dssa-temp-" + "r" * 16)
            return public

        with mock.patch.object(self.app.shares, "renew", side_effect=renew_then_replace):
            with self.assertRaisesRegex(Exception, "has ended or is not yours"):
                self.app.start_reshare("alice", PID, f"temp:{NEW_TAG}")
        self.assertEqual(self.app.jobs.started, [])
        self.assert_no_usable_key()

    def test_a_host_key_change_after_renewal_starts_nothing(self):
        real = self.app.shares.renew

        def renew_then_rekey(*args, **kwargs):
            public = real(*args, **kwargs)
            self.pins["tmp9"] = {"SHA256:replaced"}
            return public

        with mock.patch.object(self.app.shares, "renew", side_effect=renew_then_rekey):
            with self.assertRaisesRegex(Exception, "host key pinned for tmp9"):
                self.app.start_reshare("alice", PID, f"temp:{NEW_TAG}")
        self.assert_no_usable_key()

    def test_a_run_that_cannot_start_leaves_no_key(self):
        self.app.jobs.fail = JobStartError("exec failed", launched=False)
        with self.assertRaises(Exception):
            self.app.start_reshare("alice", PID, f"temp:{NEW_TAG}")
        self.assert_no_usable_key()

    def test_a_share_run_without_an_envelope_retires_the_new_key(self):
        job = self.app.start_reshare("alice", PID, f"temp:{NEW_TAG}")
        job.on_finish(SimpleNamespace(outcome=SimpleNamespace(private={}), code=2))
        self.assert_no_usable_key("not_delivered")

    def test_a_failed_post_after_renewal_can_be_renewed_again(self):
        self.app.start_reshare("alice", PID, f"temp:{NEW_TAG}")
        self.assertEqual(self.app.shares.complete(PID, b"tampered"), "failed")
        self.app.jobs = RunningJobs()  # the earlier run has finished
        self.app.start_reshare("alice", PID, f"temp:{NEW_TAG}")
        record = self.stored()
        self.assertEqual((record["generation"], [h["state"] for h in record["history"]]), (3, ["failed", "failed"]))


class RestartTests(RecoveryBase):

    def pending(self, state):
        """A link a stopped controller left pending (with its keys) or half made."""
        self.record(state=state)
        if state == "pending":
            for name in ("key.pem", "public.pem"):
                (self.app.shares.root / PID / name).write_text("k")

    def test_a_restart_retires_links_left_pending_or_half_made(self):
        for state in ("pending", "creating"):
            with self.subTest(state=state):
                self.pending(state)
                self.app.shares.detach()  # the earlier controller has stopped
                restarted = App(self.config)
                self.addCleanup(restarted.shares.detach)
                record = restarted.shares.for_owner(PID, "alice")
                self.assertEqual((record["state"], record["reason"]), ("failed", "interrupted"))
                self.assertEqual(self.keys_left(), [])
                restarted.shares.detach()
                self.app.shares.attach()

    def test_another_running_controller_keeps_its_links(self):
        self.pending("pending")
        other = App(self.config)  # self.app is still attached: not alone
        self.addCleanup(other.shares.detach)
        self.assertEqual(self.stored()["state"], "pending")
        self.assertEqual(self.keys_left(), ["key.pem", "public.pem"])

    def test_two_controllers_change_one_record_one_at_a_time(self):
        other = ShareStore(self.app.shares.root)
        entered, release, order = threading.Event(), threading.Event(), []

        def hold():
            with self.app.shares._guard(PID):
                entered.set()
                release.wait(5)
                order.append("first")

        thread = threading.Thread(target=hold)
        thread.start()
        entered.wait(5)
        waiter = threading.Thread(target=lambda: (other.retire(PID), order.append("second")))
        waiter.start()
        time.sleep(0.2)
        self.assertEqual(order, [], "the second controller waits for the plan's file lock")
        release.set()
        thread.join(5)
        waiter.join(5)
        self.assertEqual(order, ["first", "second"])


class ShareJobVisibilityTests(RecoveryBase):
    """A share run on a saved server: other users may see the server's runs,
    never this one, in the Python pages or the API."""

    def setUp(self):
        super().setUp()
        self.job = SimpleNamespace(id="00112233aabbccdd", kind="share", plan_id=PID, target="web1", user="alice",
                                   finished=None, sent=[])
        self.job.view = lambda offset=0: {"id": self.job.id, "kind": "share", "plan_id": PID, "target": "web1",
                                          "user": "alice", "running": True, "exit_code": None, "offset": 0,
                                          "text": "", "summary": None}
        self.job.send = lambda line: self.job.sent.append(line)
        self.app.jobs = RunningJobs()
        self.app.jobs.started.append(self.job)
        self.app.plan_owners.pop(PID)  # a saved server's plan: shared runs otherwise
        patcher = mock.patch("bridge.components.run.list_targets", return_value=[{"target_id": "web1", "host": "h"}])
        patcher.start()
        self.addCleanup(patcher.stop)

    def bob(self):
        response, _ = self.request("POST", "/login", f"user=bob&password={PASSWORD.replace(' ', '+')}")
        return response.getheader("Set-Cookie").split(";")[0]

    def test_python_pages(self):
        alice, bob = self.login(), self.bob()
        self.assertIn(self.job.id, self.request("GET", "/jobs", cookie=alice)[1])
        self.assertNotIn(self.job.id, self.request("GET", "/jobs", cookie=bob)[1])
        self.assertEqual(self.request("GET", f"/jobs/{self.job.id}", cookie=bob)[0].status, 404)
        self.assertEqual(self.request("GET", f"/jobs/{self.job.id}/poll?offset=0", cookie=bob)[0].status, 404)
        _, page = self.request("GET", "/jobs", cookie=bob)
        token = re.search(r'name="csrf" value="([^"]+)"', page).group(1)
        response, _ = self.request("POST", f"/jobs/{self.job.id}/input", f"csrf={token}&line=x", bob)
        self.assertNotEqual(response.status, 200)
        self.assertEqual(self.job.sent, [])
        self.assertEqual(self.request("GET", f"/jobs/{self.job.id}", cookie=alice)[0].status, 200)

    def test_the_api(self):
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

        _, bob = call("POST", "/api/login", {"user": "bob", "password": PASSWORD})
        _, alice = call("POST", "/api/login", {"user": "alice", "password": "correct horse battery"})
        self.assertEqual([j["id"] for j in call("GET", "/api/jobs", token=bob["token"])[1]["jobs"]], [])
        self.assertEqual([j["id"] for j in call("GET", "/api/jobs", token=alice["token"])[1]["jobs"]], [self.job.id])
        for url in (f"/api/jobs/{self.job.id}", f"/api/jobs/{self.job.id}/poll?offset=0"):
            self.assertEqual(call("GET", url, token=bob["token"])[0], 404, url)
        status, _ = call("POST", f"/api/jobs/{self.job.id}/input", {"line": "x"}, bob["token"], bob["csrf"])
        self.assertEqual(status, 404)
        self.assertEqual(self.job.sent, [])
        self.assertEqual(call("GET", f"/api/jobs/{self.job.id}", token=alice["token"])[0], 200)


class PinnedKeyReaderTests(RecoveryBase):
    """The listing reads known_hosts in Python (history stays process-free);
    the run is authorized by ssh-keygen. Both must agree on what is pinned."""

    def write_known_hosts(self, hashed):
        import base64
        import subprocess
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ed25519
        key = ed25519.Ed25519PrivateKey.generate().public_key().public_bytes(
            serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH).decode()
        other = ed25519.Ed25519PrivateKey.generate().public_key().public_bytes(
            serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH).decode()
        path = Path(self.tmp.name) / f"known_hosts-{hashed}"
        path.write_text(f"203.0.113.9 {key}\n198.51.100.1 {other}\n")
        if hashed:
            subprocess.run(["ssh-keygen", "-H", "-f", str(path)], capture_output=True, check=True)
        with path.open("a") as handle:  # lines that are not pins (ssh-keygen -H refuses to hash them)
            handle.write(f"@revoked 203.0.113.9 {other}\n# 203.0.113.9 {other}\nmalformed\n"
                         f"203.0.113.9 ssh-ed25519 not-base64!\n")
        return path, base64

    def test_the_python_reader_agrees_with_ssh_keygen(self):
        from bridge.components.approval import known_host_fingerprints
        from bridge.webui.app import known_hosts_fingerprints
        for hashed in (False, True):
            with self.subTest(hashed=hashed):
                path, _ = self.write_known_hosts(hashed)
                if hashed:
                    self.assertTrue(path.read_text().startswith("|1|"), "entries are hashed")
                ours = known_hosts_fingerprints(path, "203.0.113.9")
                self.assertEqual(len(ours), 1)
                self.assertEqual(ours, known_host_fingerprints("203.0.113.9", known_hosts=path) - {None})
                self.assertEqual(known_hosts_fingerprints(path, "203.0.113.99"), set())
        self.assertEqual(known_hosts_fingerprints(Path(self.tmp.name) / "missing", "203.0.113.9"), set())

    def test_a_listed_connection_the_authoritative_check_rejects_is_refused_before_renewal(self):
        with mock.patch.object(App, "pinned_keys", return_value={"SHA256:someone-else"}):
            with self.assertRaisesRegex(Exception, "host key pinned for tmp9"):
                self.app.start_reshare("alice", PID, f"temp:{NEW_TAG}")
        self.assertEqual(self.stored()["state"], "failed", "nothing renewed")
        self.assertEqual(self.app.actions, {})


class AccessSetupTests(RecoveryBase):
    """The install owner's "Set up panel access" for a panel whose access
    step did not run (2026-12-02: a correct Ubuntu 24.04 install stopped at
    the old build pin, so its report had no login and no password link)."""

    def setUp(self):
        super().setUp()
        self.record(state="failed", reason="not_delivered")
        self.save([{"component": "aapanel", "outcome": "installed"}, {"component": "swap", "outcome": "verified"}])

    def save(self, results):
        from bridge.components import run
        folder = run.runs_dir() / PID
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "summary.json").write_text(json.dumps({"status": "completed", "results": results}))

    def test_the_owner_sets_up_access_through_a_chosen_connection(self):
        before = dict(self.app.plan_owners[PID])
        job = self.app.start_access("alice", PID, f"temp:{NEW_TAG}")
        self.assertEqual((job.kind, job.argv[2:]), ("access", ["access", "tmp9", PID, KEY]))
        self.assertTrue(Path(job.env["DSSA_SHARE_PUBKEY_FILE"]).is_file())
        self.assertEqual(self.app.plan_owners[PID], before, "the plan is not rebound")
        self.assertEqual((self.stored()["state"], self.stored()["generation"]), ("pending", 2))
        self.assertEqual(self.app.actions, {})
        self.assertEqual(self.app._claim_active("tmp9", NEW_TAG, "alice")[0], "busy", "held while it runs")
        self.assertFalse(self.app.may_see_job("bob", job), "an access run is only its starter's")
        audit = [json.loads(line) for line in self.config.audit.read_text().splitlines()]
        self.assertEqual([a["panel"] for a in audit if a.get("action") == "panel_access_setup"], ["aapanel"])

    def test_without_a_share_record_the_approver_is_the_owner(self):
        import shutil
        shutil.rmtree(self.app.shares.root / PID)
        with mock.patch("bridge.webui.app.approver", return_value="alice"):
            job = self.app.start_access("alice", PID, f"temp:{NEW_TAG}")
            with self.assertRaisesRegex(Exception, "Only the user who installed the panel"):
                self.app.start_access("bob", PID, f"temp:{NEW_TAG}")
        self.assertEqual((self.stored()["owner"], self.stored()["state"], self.stored()["panel"]),
                         ("alice", "pending", "aapanel"))
        self.assertEqual(job.kind, "access")

    def test_others_and_runs_without_a_waiting_panel_are_refused(self):
        with self.assertRaisesRegex(Exception, "Only the user who installed the panel"):
            self.app.start_access("bob", PID, f"temp:{NEW_TAG}")
        self.save([{"component": "aapanel", "outcome": "installed",
                    "access": {"scheme": "https", "port": 19025, "path": "/aapanel", "username": "aapanel"}}])
        with self.assertRaisesRegex(Exception, "no installed panel waiting"):
            self.app.start_access("alice", PID, f"temp:{NEW_TAG}")
        self.assertEqual(self.app.jobs.started, [])

    def test_wrong_key_or_expired_connection_starts_nothing(self):
        self.pins["tmp9"] = {"SHA256:someone-else"}
        with self.assertRaisesRegex(Exception, "Choose one of your current connections"):
            self.app.start_access("alice", PID, f"temp:{NEW_TAG}")
        self.pins["tmp9"] = {KEY}
        self.app.temporary["tmp9"] = {**self.meta("tmp9", "alice", NEW_TAG), "expires": time.time() + 30}
        with self.assertRaisesRegex(Exception, "Choose one of your current connections"):
            self.app.start_access("alice", PID, f"temp:{NEW_TAG}")
        self.assertEqual((self.app.jobs.started, self.stored()["state"]), ([], "failed"))

    def test_a_run_that_cannot_start_leaves_no_key(self):
        self.app.jobs.fail = JobStartError("exec failed", launched=False)
        with self.assertRaises(Exception):
            self.app.start_access("alice", PID, f"temp:{NEW_TAG}")
        record = self.stored()
        self.assertEqual((record["state"], record["reason"]), ("failed", "not_started"))
        self.assertEqual(self.keys_left(), [])
        self.assertEqual(self.app.actions, {})

    def test_the_report_offers_the_setup_to_the_owner_only(self):
        from bridge.webui import report_view
        view = report_view.get_view(self.app, "alice", PID)
        self.assertEqual(view["report"]["panels"], [], "no login is shown before it is set up")
        (setup,) = view["report"]["setup"]
        self.assertEqual((setup["component"], setup["owner"]), ("aapanel", True))
        self.assertEqual([c["id"] for c in setup["connections"]], [f"temp:{NEW_TAG}"])
        self.app.plan_owners[PID] = {"owner": None, "connection": None, "target": "tmp1"}  # a shared plan
        with mock.patch.object(App, "may_see", return_value=True):
            (other,) = report_view.get_view(self.app, "bob", PID)["report"]["setup"]
        self.assertEqual((other["owner"], other["connections"]), (False, []))
        self.app.plan_owners[PID] = {"owner": "alice", "connection": OLD_TAG, "target": "tmp1"}
        self.save([{"component": "aapanel", "outcome": "installed",
                    "access": {"scheme": "https", "port": 19025, "path": "/aapanel", "username": "aapanel"}}])
        view = report_view.get_view(self.app, "alice", PID)
        self.assertEqual(view["report"]["setup"], [])
        self.assertEqual(len(view["report"]["panels"]), 1, "once set up, the login and link are shown")
