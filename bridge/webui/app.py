"""DSSA web UI on the master server (Milestone 4.46).

Standard library only. The same steps as the command line, through the
same bridge functions: plan, approve (the UI's own approval screen, with
typed names), apply (a terminal job: sudo asks on the server's own
terminal), report, resume-rollback, the install record, and batches of
servers (decision 7: one approval, applied server by server, stopping at
the first failure).

Security (docs/design/web-ui.md):
- HTTPS with the master's certificate; plain HTTP only on 127.0.0.1 (for
  a reverse proxy on the same machine).
- Login required for everything but /login and /static; sessions in
  HttpOnly, SameSite=Strict cookies; a CSRF token on every POST.
- Content-Security-Policy without inline scripts; no framing.
- Every action is appended to the web UI's audit log with the user name.
"""

import base64
import binascii
import contextlib
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import shutil
import ssl
import subprocess
import threading
import time
import urllib.parse
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

from bridge.components import run
from bridge.components.approval import (
    CONFIRMATION, ApprovalError, approve_plan, consume_approval, default_state_dir,
    known_host_fingerprints, plan_digest, preflight_plan,
)
from bridge.components.loader import load_component_definitions
from bridge.components.risk import risky_steps
from bridge.webui import account_view
from bridge.webui.version import VERSION
from bridge.webui import enrol as enrolment
from bridge.webui.auth import AuthError, Sessions, Users
from bridge.webui import pending_cleanup_view as cleanup_view
from bridge.webui import plan_view
from bridge.webui import servers_view
from bridge.webui import secret_share
from bridge.webui.jobs import Job, Jobs, JobStartError

COOKIE = "dssa_session"
PLAN_ID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
JOB_ID_RE = re.compile(r"^[0-9a-f]{16}$")
TARGET_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


class NameTaken(ValueError):
    """reserve_name refused a name that is in use (the message is for logs
    and tests; the web UI shows check_name_availability's response)."""
COMPONENT_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
OPERATIONS = ("install", "update", "remove", "adopt")
MAX_SELECTED = 25  # applications in one plan from the catalog (decision A)
STATIC = Path(__file__).with_name("static")
RECORD_TTL = 60  # seconds an install record read is reused for the catalog page
TEMP_WINDOW = 3600  # requirements item 2, decision 2b: temporary access lasts 60 minutes
TEMP_MARGIN = 300   # end temporary access this long before its key expires
CATEGORY_LABELS = {
    "webserver": "Web servers", "database": "Databases", "cache": "Caches",
    "runtime": "Runtimes", "proxy_ssl": "Proxies and TLS", "container": "Containers",
    "control_panel": "Control panels", "system": "System", "tool": "Tools",
}
# What the catalog offers for one application (the planner still decides).
RECORDED_OPERATIONS = ("update", "remove")
UNRECORDED_OPERATIONS = ("install", "adopt")
OPERATION_LABELS = {"install": "Install", "update": "Update", "remove": "Remove", "adopt": "Adopt (let DSSA manage it)"}


def esc(value):
    return html.escape(str(value), quote=True)


class Config:
    """Paths the web UI uses. Everything private lives under ``home``."""

    def __init__(self, home, definitions_dir=None, master_key=None, known_hosts=None, testing=False):
        self.home = Path(home)
        # Release (the default, owner decision 2026-12-01): no lab servers and
        # no draft components anywhere in the web UI. Testing (serve
        # --testing) keeps the lab flag and the lab-only draft gate.
        self.testing = bool(testing)
        self.users = self.home / "users.json"
        self.inventory = self.home / "inventory.json"
        self.audit = self.home / "audit.jsonl"
        self.definitions_dir = definitions_dir
        self.master_key = Path(master_key or Path.home() / ".ssh/dssa_master_ed25519")
        self.known_hosts = Path(known_hosts or os.environ.get("DSSA_KNOWN_HOSTS") or Path.home() / ".ssh/known_hosts")


class App:
    def __init__(self, config, jobs=None, clock=time.monotonic, upgrade=True):
        self.config = config
        self.users = Users(config.users)
        self.sessions = Sessions(self.users, clock)
        self.jobs = jobs or Jobs()
        self.pending = {}   # host-key scans awaiting confirmation, by token
        self.batches = {}   # batch id -> {"plans": [...], "user", "jobs": [], "state"}
        self.records = {}   # target -> (read at, record) for the catalog page
        self.temporary = {}  # target -> meta of a temporary server (item 2), from <home>/temporary
        # plan ID -> {"owner", "connection", "target"} for plans made on a
        # temporary server, kept on disk so a reused name never inherits them.
        self.plan_owners = {}
        # target -> actions (approve, apply, report, resume) between their
        # authorization and their job's start; access cannot end meanwhile.
        self.actions = {}
        self.connecting = set()  # names being enrolled (saved or temporary), see reserve_name
        # target -> meta of a connection whose removal a restart interrupted
        # (round 9): not active, retried by the sweep, its name still taken.
        self.cleanup_pending = {}
        # Owner-only Secret Share links for aaPanel (private, owner-scoped).
        self.shares = secret_share.ShareStore(config.home / "secret-shares")
        # Saved servers removed in the web UI: their plans and reports stay
        # readable (read-only) for everyone who could read them before.
        self.removed_servers = self.load_removed_servers()
        self.lock = threading.Lock()
        # Links a restart left half made fail as "interrupted", unless another
        # controller shares this folder (its runs may be in progress).
        try:
            self.shares.attach()
        except OSError:
            pass  # never in the way of the web UI starting
        self.load_temporary()
        self.load_plan_owners()
        if upgrade:  # plan-owners --dry-run looks without writing
            self.upgrade_legacy_plans()

    # --- helpers --------------------------------------------------------------

    def audit(self, user, action, **details):
        line = json.dumps({"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                           "user": user, "action": action, **details}, sort_keys=True)
        self.config.home.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(self.config.audit, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "a") as handle:
            handle.write(line + "\n")

    def inventory(self, target=None):
        temp = self.temporary.get(target)
        if temp:
            return str(self.temp_dir(target) / "inventory.json")
        return str(self.config.inventory)

    def access(self, target):
        """Extra arguments for the run helpers: a temporary server's own known_hosts."""

        if target in self.temporary:
            return {"known_hosts": str(self.temp_dir(target) / "known_hosts")}
        return {}

    # --- temporary servers (requirements item 2) ----------------------------------

    def temp_dir(self, target):
        return self.config.home / "temporary" / target

    @staticmethod
    def valid_meta(meta, name):
        """Round 12: a connection record DSSA can act on: an object for this
        folder, with a valid tag, owner, numeric expiry and inventory entry.
        Anything else (a list, a string, a record of another folder) is
        invalid metadata, and the name stays reserved."""

        return (isinstance(meta, dict) and meta.get("target_id") == name
                and isinstance(meta.get("tag"), str) and bool(enrolment.TAG_RE.fullmatch(meta["tag"]))
                and isinstance(meta.get("owner"), str)
                and isinstance(meta.get("expires"), (int, float)) and not isinstance(meta.get("expires"), bool)
                and isinstance(meta.get("entry"), dict))

    def load_temporary(self):
        root = self.config.home / "temporary"
        if not root.is_dir():
            return
        ended, intents = self.ended_connections(), self.listed_intents()
        unlisted = intents is None  # the intents exist but cannot be listed
        intents = intents or set()
        records = {tag: self.read_cleanup(tag) for tag in intents}
        by_target = {r["target"]: (tag, r) for tag, r in records.items() if r and r.get("target")}
        found = set()
        for folder in sorted(root.iterdir()):
            name = folder.name
            if not TARGET_RE.fullmatch(name):
                continue
            try:
                meta = json.loads((folder / "meta.json").read_text())
                if not self.valid_meta(meta, name):
                    raise ValueError("invalid connection record")  # round 12
            except FileNotFoundError:
                # No meta.json: only a confirmed removal or an expiry deletes it, so
                # this is a leftover (round 7); a same-name enrolment clears it.
                continue
            except (OSError, ValueError):
                # Round 11: unreadable. It may be an ended connection, a pending
                # cleanup or a live one: never active, never freed. Reserved as
                # pending, its intent kept, until meta.json can be read again.
                tag, record = by_target.get(name, (None, None))
                self.cleanup_pending[name] = {
                    "target_id": name, "tag": tag, "unreadable": True,
                    "owner": (record or {}).get("owner"), "expires": (record or {}).get("expires"),
                    "retire_only": bool((record or {}).get("removed"))}
                if tag:
                    found.add(tag)
                continue
            tag = meta["tag"]
            if tag in intents or unlisted:
                # Round 9: DSSA stopped during its removal, maybe right after the
                # server removed the key. Round 10: also a removal with no answer,
                # or one whose retirement could not be recorded. Not active; the
                # sweep retries it, and the name stays taken until that succeeds.
                if (records.get(tag) or {}).get("removed"):
                    meta["retire_only"] = True  # round 11: confirmed before
                self.cleanup_pending[name] = meta
                found.add(tag)
                continue
            if tag in ended:
                # Round 8: its key was removed or expired, but the folder could
                # not be deleted or moved. Never active again; a same-name
                # enrolment clears it (add_temporary -> clear_leftover).
                continue
            self.temporary[name] = meta
        for connection in intents - found:
            if records.get(connection) is not None:
                self.drop_cleanup(connection)  # its folder is gone: nothing left to do
            # an intent that cannot be read is never dropped

    def ended_root(self):
        return self.config.home / "temporary-ended"

    def mark_ended(self, connection):
        """Record outside the connection's folder that its key is gone
        (removed or expired), so a folder that cannot be deleted is never
        loaded as active after a restart (Codex review, round 8). Returns
        None, or the error when the record could not be written."""

        try:
            if not enrolment.TAG_RE.fullmatch(connection or ""):
                raise ValueError(f"invalid connection tag {connection!r}")
            self.ended_root().mkdir(mode=0o700, exist_ok=True)
            fd = os.open(self.ended_root() / connection, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            try:
                os.write(fd, time.strftime("%Y-%m-%dT%H:%M:%SZ\n", time.gmtime()).encode())
                os.fsync(fd)
            finally:
                os.close(fd)
            return None
        except (OSError, ValueError) as error:
            return error

    def ended_connections(self):
        """Tags whose key was removed or expired: the ended records, plus the
        audit log's removed/expired lines (for a record that failed)."""

        ended = set()
        try:
            ended.update(p.name for p in self.ended_root().iterdir() if enrolment.TAG_RE.fullmatch(p.name))
        except OSError:
            pass
        try:
            with open(self.config.audit, encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    if '"temp_access_removed"' in line or '"temp_access_expired"' in line:
                        try:
                            entry = json.loads(line)
                        except ValueError:
                            continue
                        if entry.get("action") in ("temp_access_removed", "temp_access_expired"):
                            ended.add(entry.get("connection"))
        except OSError:
            pass
        ended.discard(None)
        return ended

    def clear_leftover(self, target):
        """Get a temporary folder out of the name's way (Codex review, round 7).

        Deletes it; if that leaves anything, moves what is left to
        <home>/temporary-leftover/ (same file system, one rename), where it
        is never loaded as a connection. Returns (cleared, note): cleared is
        False only when the folder still blocks the name; note says what was
        left and where, for the audit line and the error shown."""

        folder = self.temp_dir(target)
        try:
            enrolment.discard_temporary_access(folder)
        except Exception:
            pass
        if not os.path.lexists(folder):
            return True, None
        aside = self.config.home / "temporary-leftover" / f"{target}-{secrets.token_hex(8)}"
        try:
            aside.parent.mkdir(mode=0o700, exist_ok=True)
            os.rename(folder, aside)
        except OSError as error:
            return False, f"{folder} could not be deleted or moved aside ({error})"
        shutil.rmtree(aside, ignore_errors=True)
        if os.path.lexists(aside):
            return True, f"what could not be deleted was moved to {aside}"
        return True, None

    def temporary_of(self, user):
        return sorted((m for m in self.temporary.values() if m["owner"] == user), key=lambda m: m["target_id"])

    @contextlib.contextmanager
    def reserve_name(self, name):
        """Hold a server name while it is being enrolled, saved or temporary
        (Codex review, round 6): one enrolment per name at a time, and never
        a name that is saved, connected for a setup, or being enrolled."""

        if not TARGET_RE.fullmatch(name or ""):
            raise ValueError("Invalid server name (lower case letters, digits, _ and -).")
        with self.lock:
            if name in self.cleanup_pending:
                raise NameTaken(f"Access of an earlier connection to {name} is still being removed; "
                                "try again in a few minutes.")
            if name in self.temporary or name in self.connecting:
                raise NameTaken(f"A server named {name} already exists.")
            self.connecting.add(name)
        try:
            # Checked while reserved: a saved enrolment of this name holds the
            # same reservation, so nobody can add it between here and the end.
            if any(t["target_id"] == name for t in self.targets()):
                raise NameTaken(f"A server named {name} already exists.")
            yield name
        finally:
            with self.lock:
                self.connecting.discard(name)

    def add_temporary(self, user, pending, password, fingerprint):
        with self.reserve_name(pending["name"]) as name:
            # Not connected (the reservation says so), so a folder with this
            # name is left from an ended connection whose deletion failed.
            if os.path.lexists(self.temp_dir(name)):
                cleared, note = self.clear_leftover(name)
                self.audit(user, "temp_leftover_cleared" if cleared else "temp_leftover_blocked",
                           target=name, **({"leftover": note} if note else {}))
                if not cleared:
                    raise ValueError(f"A folder left from an earlier connection to {name} could not be "
                                     f"cleared: {note}. Remove it on the web UI host, then connect again.")
            return self._add_temporary(user, pending, password, fingerprint, name)

    def add_saved(self, user, pending, password, fingerprint):
        with self.reserve_name(pending["name"]) as name:
            entry = enrolment.enrol(name, pending["host"], pending["port"], pending["user"], password,
                                    fingerprint, pending["keys"], self.config.master_key,
                                    self.config.known_hosts, self.config.inventory, pending["lab"])
        if entry["target_id"] in self.removed_servers:
            with self.lock:
                self.removed_servers.pop(entry["target_id"], None)
                self._save_removed_servers()
        self.audit(user, "server_added", target=entry["target_id"], host=entry["host"], fingerprint=fingerprint)
        return entry

    def _add_temporary(self, user, pending, password, fingerprint, name):
        meta = enrolment.temporary_access(name, pending["host"], pending["port"], pending["user"], password,
                                          fingerprint, pending["keys"], self.temp_dir(name), user,
                                          pending["lab"], TEMP_WINDOW)
        with self.lock:
            self.temporary[name] = meta
        self.audit(user, "temp_access_created", target=name, host=meta["host"], fingerprint=fingerprint,
                   connection=meta["tag"],
                   expires=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(meta["expires"])))
        return meta

    def require_owner(self, user, target):
        """A temporary server is its owner's only: planning, approval, apply,
        report and resume all refuse anyone else."""

        meta = self.temporary.get(target)
        if meta is not None and meta["owner"] != user:
            raise ApprovalError(f"{target} is another user's temporary server.")

    def plans_dir(self):
        return self.config.home / "temporary-plans"

    def load_plan_owners(self):
        root = self.plans_dir()
        if not root.is_dir():
            return
        for path in root.glob("*.json"):
            try:
                owner = json.loads(path.read_text())
            except (OSError, ValueError):
                continue
            if PLAN_ID_RE.fullmatch(path.stem) and isinstance(owner, dict):
                self.plan_owners[path.stem] = owner

    def write_plan_owner(self, plan_id, owner):
        """Persist one ownership record (exclusive create, 0600) and keep it
        in memory. An existing record is never overwritten."""

        root = self.plans_dir()
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = root / f"{plan_id}.json"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(fd, "w") as handle:
                json.dump(owner, handle)
                handle.flush()
                os.fsync(handle.fileno())
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        self.plan_owners[plan_id] = owner

    def bind_plan(self, user, plan_id, target, connection=None):
        """Bind a plan made on a temporary server to its owner and to that
        connection's unique tag (Codex review, 2026-11-26)."""

        self.write_plan_owner(plan_id, {"owner": user, "connection": connection or self.temporary[target]["tag"],
                                        "target": target, "source": "bound"})

    def unbind_plan(self, plan_id):
        self.plan_owners.pop(plan_id, None)
        (self.plans_dir() / f"{plan_id}.json").unlink(missing_ok=True)

    # --- plans made before ownership records (Codex follow-up, 2026-11-26) -------

    def legacy_plan_owners(self):
        """{plan_id: record} for stored plans that have no ownership record,
        decided from this web UI's audit log. Nothing is written here.

        - Inside exactly one temporary-access interval of its server name, and
          planned in this web UI by that interval's owner: that owner, with
          no connection (the old connection has ended; no action is allowed).
        - Inside an interval otherwise (no web plan line, another user, or
          overlapping intervals): ambiguous, nobody sees it or acts on it.
        - Outside every interval, for a server not saved now: ambiguous.
        - Outside every interval, for a saved server: no record (shared, as
          before)."""

        events = []
        try:
            with open(self.config.audit) as handle:
                for line in handle:
                    try:
                        events.append(json.loads(line))
                    except ValueError:
                        continue
        except FileNotFoundError:
            pass
        intervals, open_ = [], {}
        planned = {}
        for event in events:
            action, target = event.get("action"), event.get("target")
            if action == "temp_access_created" and target:
                if target in open_:  # never closed: assume it ran to its expiry
                    intervals.append(open_.pop(target))
                open_[target] = {"target": target, "owner": event.get("user"), "start": event.get("time", ""),
                                 "end": event.get("expires", ""), "connection": event.get("connection")}
            elif action == "temp_access_removed" and target in open_:
                interval = open_.pop(target)
                interval["end"] = min(interval["end"] or event.get("time", ""), event.get("time", ""))
                intervals.append(interval)
            elif action == "plan" and event.get("plan_id"):
                planned[event["plan_id"]] = event
        intervals += open_.values()
        saved = {entry["target_id"] for entry in self.targets()}
        out = {}
        directory = run.plans_dir()
        paths = sorted(directory.glob("*.json")) if directory.is_dir() else []
        for path in paths:
            plan_id = path.stem
            if not PLAN_ID_RE.fullmatch(plan_id) or plan_id in self.plan_owners:
                continue
            try:
                document = json.loads(path.read_text())
                target = document["target"]["target_id"]
                created = document.get("created_at", "")
            except (OSError, ValueError, KeyError, TypeError):
                continue
            line = planned.get(plan_id)
            when = (line or {}).get("time") or created
            if line and line.get("target") != target:
                inside = None
            else:
                inside = [i for i in intervals if i["target"] == target and i["start"] <= when <= (i["end"] or "~")]
            record = {"owner": None, "connection": None, "target": target, "source": "ambiguous"}
            if inside is not None and len(inside) == 1 and line and line.get("user") == inside[0]["owner"]:
                record = {"owner": inside[0]["owner"], "connection": None, "target": target,
                          "source": "legacy-audit"}
            elif inside == [] and target in saved:
                continue
            out[plan_id] = record
        return out

    def upgrade_legacy_plans(self):
        """Record ownership for plans made before records existed. Repeatable:
        existing records are never changed, and each run writes only what is
        missing. Returns the records written."""

        found = self.legacy_plan_owners()
        written = {}
        for plan_id, record in found.items():
            try:
                self.write_plan_owner(plan_id, record)
            except FileExistsError:
                continue
            written[plan_id] = record
            self.audit(None, "plan_owner_upgraded", plan_id=plan_id, target=record["target"],
                       owner=record["owner"], source=record["source"])
        return written

    def require_plan_owner(self, user, plan_id, target):
        """Approval, apply, report and resume: a plan made on a temporary
        server stays its owner's, and acts only through the same connection.
        A plan for a saved server never acts through a temporary one."""

        owner = self.plan_owners.get(plan_id)
        meta = self.temporary.get(target)
        if owner is not None:
            if owner["owner"] is None:
                raise ApprovalError("Nobody can use this plan: who made it on which connection is not known. "
                                    "Make a new plan.")
            if owner["owner"] != user:
                raise ApprovalError("This plan was made on another user's temporary server.")
            if owner["connection"] is None:
                raise ApprovalError(f"This plan was made on an earlier temporary connection to {target}, "
                                    "before ownership was recorded. Make a new plan.")
            if meta is None or meta.get("tag") != owner["connection"]:
                raise ApprovalError(f"This plan was made for an earlier connection to {target}, "
                                    "which has ended. Connect again and make a new plan.")
            return
        if meta is not None:
            raise ApprovalError(f"This plan was not made on the temporary server {target}. "
                                "Make a new plan.")

    def load_removed_servers(self):
        path = self.config.home / "removed-servers.json"
        try:
            data = json.loads(path.read_text()) if path.is_file() and not path.is_symlink() else {}
        except (OSError, ValueError):
            data = {}
        return {k: v for k, v in data.items() if isinstance(k, str) and TARGET_RE.fullmatch(k) and isinstance(v, dict)}

    def _save_removed_servers(self):
        path = self.config.home / "removed-servers.json"
        temporary = path.with_name(path.name + ".tmp")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as handle:
            json.dump(self.removed_servers, handle, indent=1)
        os.replace(temporary, path)

    def remove_saved(self, user, target, typed):
        """Remove a saved server (any signed-in user, as saved servers are
        shared): its inventory entry and pinned host keys. Refused while a
        run or action uses it. Its plans and reports stay readable."""

        if not TARGET_RE.fullmatch(target or ""):
            raise ValueError("Invalid server.")
        if (typed or "").strip() != target:
            raise ApprovalError(f"Type {target} to confirm the removal; nothing was removed.")
        with self.lock:
            if target in self.temporary:
                raise ApprovalError(f"{target} is a temporary connection; end its access from the Workspace instead.")
            if not any(e["target_id"] == target for e in self.targets()):
                raise KeyError(f"There is no saved server named {target}.")
            if self.actions.get(target) or self.running_on(target):
                raise ApprovalError(f"A run is in progress on {target}; remove it once the run has finished.")
            try:
                entry = enrolment.remove_saved(target, self.config.inventory, self.config.known_hosts)
            except enrolment.EnrolError as error:
                raise ApprovalError(str(error)) from None
            self.removed_servers[target] = {"host": entry.get("host"), "removed_at": int(time.time()), "by": user}
            self._save_removed_servers()
            self.records.pop(target, None)
        self.audit(user, "server_removed", target=target, host=entry.get("host"))
        return entry

    def removed_server(self, target):
        """A saved server removed in the web UI (and not saved again)."""
        return target in self.removed_servers and not any(e["target_id"] == target for e in self.targets())

    def historical(self, plan_id, target):
        """True for a plan made on a temporary connection that is not the live
        one any more: legacy (no connection recorded), ended, or replaced by
        another connection with the same name. It can be read, never used."""

        owner = self.plan_owners.get(plan_id)
        if owner is None:
            # A saved server's plan: read-only once the server was removed.
            return self.removed_server(target)
        meta = self.temporary.get(target)
        return owner["connection"] is None or meta is None or meta.get("tag") != owner["connection"]

    def connection_host(self, plan_id):
        """The address a bound temporary plan's own connection used, from the
        local audit line that created it (offline; None when unknown)."""

        owner = self.plan_owners.get(plan_id) or {}
        tag = owner.get("connection")
        if not tag or not owner.get("owner"):
            return None
        host = None
        try:
            with open(self.config.audit, encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    try:
                        event = json.loads(line)
                    except (ValueError, RecursionError):
                        continue
                    if (isinstance(event, dict) and event.get("action") == "temp_access_created"
                            and event.get("connection") == tag and event.get("user") == owner["owner"]
                            and event.get("target") == owner.get("target")):
                        host = event.get("host")
        except OSError:
            return None
        return host if isinstance(host, str) and enrolment.HOST_RE.fullmatch(host) else None

    @contextlib.contextmanager
    def bound_action(self, user, plan_id):
        """Approve, apply, report and resume act through the connection that
        was authorized, from preflight to job start (Codex review of round 3).

        The stored plan's owner and connection are checked first (before
        anything reads the target), the connection is captured, and the
        action is registered so access cannot end until it finishes. Each
        step that uses the connection calls still_bound() under the lock."""

        _, plan, _ = run.load_plan(plan_id)
        target = plan["target"]["target_id"]
        with self.lock:
            self.require_plan_owner(user, plan_id, target)
            self.require_owner(user, target)
            meta = self.temporary.get(target)
            action = SimpleNamespace(target=target, plan=plan, tag=meta["tag"] if meta else None,
                                     host=meta["host"] if meta else None,
                                     inventory=self.inventory(target), access=self.access(target),
                                     env=self.env(target))
            self.still_bound(action)
            self.actions[target] = self.actions.get(target, 0) + 1
        try:
            yield action
        finally:
            with self.lock:
                left = self.actions.get(target, 1) - 1
                if left:
                    self.actions[target] = left
                else:
                    self.actions.pop(target, None)

    def still_bound(self, action):
        """Refuse unless the authorized connection is still the live one.
        Callers hold self.lock."""

        meta = self.temporary.get(action.target)
        if action.tag is None:
            if meta is not None:
                raise ApprovalError(f"{action.target} became a temporary server during this action, so nothing "
                                    "was used. Make a new plan.")
            return
        if meta is None or meta.get("tag") != action.tag or meta.get("ending"):
            raise ApprovalError(f"Access to {action.target} ended or was replaced during this action, so "
                                "nothing was used and no approval was consumed. Connect again and make a new plan.")
        if meta["expires"] - time.time() < TEMP_MARGIN:
            raise ApprovalError(f"Access to {action.target} ends in under {TEMP_MARGIN // 60} minutes, so nothing "
                                "was started. Connect again and make a new plan.")

    def may_see(self, user, target, plan_id=None, run_by=None):
        """Plans and runs on saved servers are shared with every signed-in
        user. A temporary server's plans and runs are their owner's only,
        decided by the plan's recorded owner first, never by whichever server
        has that name now (Codex review, 2026-11-26)."""

        owner = self.plan_owners.get(plan_id)
        if owner is not None:
            return owner["owner"] is not None and owner["owner"] == user
        saved = any(entry["target_id"] == target for entry in self.targets()) or self.removed_server(target)
        if plan_id is not None:
            # Every plan made on a temporary server has a record (bound before
            # it is stored, or upgraded at start), so a plan without one is a
            # saved server's: shared, never its name's current temporary owner's.
            return saved
        meta = self.temporary.get(target)
        if meta is not None:
            return meta["owner"] == user
        return saved or (user is not None and run_by == user)

    def running_on(self, target):
        return any(j.target == target and j.finished is None for j in self.jobs.recent(1000))

    def end_temporary(self, user, target, reason, connection):
        """Remove the key line and the private folder of the connection with
        this tag. Returns True when that connection is gone (now or before).

        Bound to the caller's connection (Codex review, round 5): a stale
        caller whose connection has already ended never touches a newer
        connection with the same name. One removal runs at a time: a second
        caller backs off while the first is removing. An action in progress
        or a running job keeps its connection until it ends."""

        claim, meta = self._claim_active(target, connection)
        if claim == "stale":
            return True
        if claim == "busy":
            return False
        return self._remove_connection(user, target, meta, reason, self.temporary)

    def _claim_active(self, target, connection, owner=None):
        """Mark an active connection "ending" for its removal. Returns
        ("claimed", meta), ("stale", None) or ("busy", None)."""

        with self.lock:
            meta = self.temporary.get(target)
            if meta is None or meta.get("tag") != connection or (owner is not None and meta.get("owner") != owner):
                return "stale", None
            if meta.get("ending"):
                return "busy", None  # another removal is in progress
            if self.actions.get(target) or self.running_on(target):
                return "busy", None
            # From here no action may start on it (still_bound refuses), and no
            # new connection can take the name while it is still listed.
            meta["ending"] = True
            return "claimed", meta

    def end_temporary_result(self, user, target, reason, connection):
        """End access for the web UI's End button: like end_temporary, but
        only for the owner, and returns the settled outcome as a result code
        (pending-cleanup UI spec, section 7.1) plus the key's expiry."""

        if not TARGET_RE.fullmatch(target or "") or not connection:
            return "stale", None
        claim, meta = self._claim_active(target, connection, owner=user)
        if claim != "claimed":
            return claim, None
        result = self._removal(user, target, meta, reason, self.temporary)
        if result["outcome"] == "done":
            code = self._done_code(result)
        elif result["outcome"] == "pending":
            code = "pending_retire" if result["retire_only"] else "pending_unknown"
        else:
            code = "refused_active"
        return code, meta.get("expires")

    @staticmethod
    def _done_code(result):
        """The banner for a released name (UI spec, Round 2): when the earlier
        connection's folder is still in the name's place, say the name was
        released without promising that a new connection will work."""

        if result["audit_error"]:
            return "done_audit_failed"
        code = "expired" if result["expired_key"] else "removed"
        return code + "_leftover" if result["leftover"] else code

    def _remove_connection(self, user, target, meta, reason, table, resumed=False):
        """The removal for existing callers: True when the connection is gone.
        An audit failure is raised (as OSError) after the state is settled."""

        result = self._removal(user, target, meta, reason, table, resumed)
        error = result["audit_error"]
        if error is not None:
            if result["removed"] or result["expired"]:
                raise OSError(f"Access to {target} was removed, but the audit log could not be "
                              f"written: {error}") from error
            raise error
        return result["removed"] or result["expired"]

    def _removal(self, user, target, meta, reason, table, resumed=False):
        """The removal itself, for a connection marked "ending" in table
        (self.temporary, or self.cleanup_pending after a restart).

        Round 9: the cleanup intent is saved before the server is asked to
        remove the key. If DSSA stops anywhere after that, before its ended
        record or audit line, the next start finds the intent, keeps the
        connection out of the active list and retries (the key removal is
        idempotent: it removes the line if it is still there)."""

        connection = meta["tag"]
        removed = expired = retired_only = present = leftover = False
        audit_error = None
        outcome = None  # "done", "pending" or "refused"; None: DSSA stopped part-way
        try:
            unknown, detail = False, None
            if resumed and (meta.get("retire_only") or connection in self.ended_connections()):
                retired_only = True
                # Recorded as removed (or expired) before: only its retirement
                # is left. Its key no longer logs in, so do not ask the server.
                # Round 11: retire_only is kept in the pending state and its
                # intent, so this holds even when the ended record and the
                # audit line both failed.
                removed = True
            elif failed := self.mark_cleanup(connection, target, meta):
                # Without the intent a stop right after removing would reload the
                # connection as active, so nothing is removed this time.
                detail = f"the cleanup could not be recorded before removing: {failed}"
            else:
                try:
                    removed = enrolment.end_temporary_access(self.temp_dir(target))
                    present = removed is False  # the server confirmed the line is still there
                except enrolment.RemovalUnknown as error:
                    # Round 10: asked, but no answer (a lost reply, a timeout, a
                    # refused login). The key may be gone: never active again.
                    unknown, detail = True, str(error)
                except Exception as error:  # an unreadable record: the server was not asked
                    detail = str(error) or type(error).__name__
            expired = not removed and meta.get("expires") is not None and time.time() >= meta["expires"]
            extra = {"error": detail} if detail and not (removed or expired) else {}
            if resumed:
                extra["resumed"] = True
            if removed or expired:
                # Written before anything else can fail: after a restart this
                # connection is never loaded as active (round 8).
                failed = self.mark_ended(connection)
                if failed:
                    extra["ended_record_error"] = str(failed)
                # Expired: the key stopped working at its expiry-time, so nothing is
                # left to log in with. Either way the folder must go, or be moved
                # out of the name's way (round 7) so the name can connect again.
                _, note = self.clear_leftover(target)
                if note:
                    extra["leftover"] = note
                # Round 10: unrecorded retirement with the original folder still
                # there: keep the intent, so a restart neither loads it as active
                # nor frees its name; the sweep retries the retirement.
                leftover = os.path.lexists(self.temp_dir(target))  # checked before the name is released
                stuck = failed is not None and leftover
                outcome = "pending" if stuck else "done"
                if stuck:
                    # Round 11: confirmed, so the retry only retires it locally.
                    meta["retire_only"] = True
                    failed = self.mark_cleanup(connection, target, meta, removed=True)
                    if failed:
                        extra["intent_error"] = str(failed)
            else:
                outcome = "pending" if unknown else "refused"
            if outcome == "pending":
                extra["pending"] = True
            what = ("temp_access_removed" if removed else "temp_access_expired" if expired
                    else "temp_access_remove_unknown" if unknown else "temp_access_remove_failed")
            # Audit first, then settle: whoever sees it gone also finds the audit line.
            try:
                self.audit(user, what, target=target, reason=reason, connection=connection, **extra)
            except OSError as error:
                audit_error = error  # reported by the caller, after settling
        finally:
            # Round 10: the intent and the tables are settled under one lock,
            # before "ending" is cleared, so no retry of this tag can start
            # (and write its own intent) until they agree.
            with self.lock:
                self._settle(target, meta, table, outcome, resumed)
        past = meta.get("expires") is not None and time.time() >= meta["expires"]
        return {"outcome": outcome, "removed": removed, "expired": expired, "unknown": unknown,
                "present": present, "leftover": outcome == "done" and leftover,
                "retire_only": bool(meta.get("retire_only")), "audit_error": audit_error,
                # The key's own end, for the banners: expired now, or retired after its expiry.
                "expired_key": expired or (retired_only and past)}

    def _settle(self, target, meta, table, outcome, resumed):
        """Called with self.lock held. Round 6: never leaves "ending" set."""

        connection = meta["tag"]
        if outcome == "done":
            self.drop_cleanup(connection)  # the ended record now speaks for it
            if table.get(target) is meta:  # forget only this connection
                table.pop(target)
                self.records.pop(target, None)
        elif outcome == "pending":
            # Not active; the name stays taken; the sweep retries (resume_cleanup).
            if table is not self.cleanup_pending and table.get(target) is meta:
                table.pop(target)
                self.records.pop(target, None)
                self.cleanup_pending[target] = meta
        elif outcome == "refused" and not resumed:
            # The server confirmed the key is still there (or was not asked):
            # it stays active until its expiry, after a restart too.
            self.drop_cleanup(connection)
        # outcome None: DSSA stopped part-way (SystemExit, KeyboardInterrupt);
        # the intent stays, so the next start retries instead of guessing.
        meta.pop("ending", None)

    def cleanup_root(self):
        return self.config.home / "temporary-cleanup"

    def mark_cleanup(self, connection, target, meta=None, removed=False):
        """Save the intent to remove this connection's key (round 9).

        Round 11: it also keeps the owner and expiry (a start that cannot read
        the connection's own meta.json still knows them) and, once the server
        confirmed the removal or the key expired, removed=True, so a retry
        only retires it locally and never asks the server again."""

        try:
            if not enrolment.TAG_RE.fullmatch(connection or ""):
                raise ValueError(f"invalid connection tag {connection!r}")
            self.cleanup_root().mkdir(mode=0o700, exist_ok=True)
            fd = os.open(self.cleanup_root() / connection, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW,
                         0o600)
            try:
                record = {"target": target, "connection": connection, "at": int(time.time()),
                          "owner": (meta or {}).get("owner"), "expires": (meta or {}).get("expires"),
                          "removed": bool(removed)}
                os.write(fd, (json.dumps(record) + "\n").encode())
                os.fsync(fd)
            finally:
                os.close(fd)
            return None
        except (OSError, ValueError) as error:
            return error

    def drop_cleanup(self, connection):
        try:
            os.unlink(self.cleanup_root() / connection)
        except OSError:
            pass  # a leftover intent only makes the next start retry a removal

    def cleanup_intents(self):
        intents = self.listed_intents()
        return set() if intents is None else intents

    def listed_intents(self):
        """The intent tags; None when the folder exists but cannot be listed."""

        try:
            return {p.name for p in self.cleanup_root().iterdir() if enrolment.TAG_RE.fullmatch(p.name)}
        except FileNotFoundError:
            return set()
        except OSError:
            return None

    def read_cleanup(self, connection):
        """An intent's record, or None when it cannot be read."""

        try:
            record = json.loads((self.cleanup_root() / connection).read_text())
            return record if isinstance(record, dict) and record.get("connection") == connection else None
        except (OSError, ValueError):
            return None

    def resume_cleanup(self):
        """Retry the removals a restart interrupted (round 9). Each stays
        pending, its name reserved, until its key is removed or has expired.
        The claim is shared with the manual retry (UI spec, section 6.1)."""

        for target in list(self.cleanup_pending):
            claim, meta = self._claim_pending_cleanup(target)
            if claim == "claimed":
                self._removal(meta["owner"], target, meta, "cleanup resumed after a restart",
                              self.cleanup_pending, resumed=True)

    def _claim_pending_cleanup(self, target, owner=None, connection=None):
        """One claim for the sweeper and the manual retry (UI spec, 6.1).

        Returns ("claimed", meta) with meta marked "ending", or one of
        ("refused" | "in_progress" | "needs_repair", None). A manual caller
        (owner given) is refused for an absent entry, another or unknown
        owner, or another connection tag, and identity is checked again after
        every unlocked step, before anything owner-specific is returned."""

        manual = owner is not None

        def mine(meta):
            return not manual or (meta.get("owner") == owner and meta.get("tag") == connection)

        with self.lock:
            meta = self.cleanup_pending.get(target)
            if meta is None or not mine(meta):
                return ("refused", None) if manual else ("skipped", None)
            if meta.get("ending"):
                return "in_progress", None
        repair = False
        if meta.get("unreadable"):
            fresh = self.reread_pending(target, meta)
            repair, meta = fresh is None, fresh or meta
        if not repair and not self.intent_allows_retry(meta):
            repair = True  # its intent cannot be read: never overwritten, no SSH
        with self.lock:
            current = self.cleanup_pending.get(target)
            if current is not meta or not mine(current):
                return ("refused", None) if manual else ("skipped", None)
            if repair:
                return "needs_repair", None
            if current.get("ending"):
                return "in_progress", None
            current["ending"] = True
            return "claimed", current

    def retry_cleanup(self, user, target, connection):
        """The owner's Retry cleanup button (UI spec, section 7.2): returns a
        result code and the key's expiry."""

        if not TARGET_RE.fullmatch(target or "") or not connection:
            return "refused", None
        claim, meta = self._claim_pending_cleanup(target, owner=user, connection=connection)
        if claim != "claimed":
            return claim, None
        result = self._removal(user, target, meta, "cleanup retried by the user", self.cleanup_pending,
                               resumed=True)
        if result["outcome"] == "done":
            code = self._done_code(result)
        elif result["outcome"] == "pending" and result["retire_only"]:
            code = "pending_retire"
        elif result["present"]:
            code = "pending_present"  # confirmed still installed: still pending, name still reserved
        else:
            code = "pending_unknown"  # no answer, or the server was not asked
        return code, meta.get("expires")

    def intent_state(self, tag):
        """Read only: "none", "ok", "removed" or "unreadable" (UI spec 4.2)."""

        if not enrolment.TAG_RE.fullmatch(tag or ""):
            return "unreadable"
        try:
            os.lstat(self.cleanup_root() / tag)
        except FileNotFoundError:
            return "none"
        except OSError:
            return "unreadable"
        record = self.read_cleanup(tag)
        if record is None:
            return "unreadable"
        return "removed" if record.get("removed") else "ok"

    def pending_state(self, meta, now=None):
        """The pending-cleanup sub-state shown to its owner (UI spec 4.2)."""

        now = time.time() if now is None else now
        if meta.get("ending"):
            return "removing"
        if meta.get("unreadable") or self.intent_state(meta.get("tag")) == "unreadable":
            return "needs_repair"
        if meta.get("expires") is not None and now >= meta["expires"]:
            return "expired_retiring"
        if meta.get("retire_only") or self.intent_state(meta.get("tag")) == "removed":
            return "retiring"
        return "pending"

    def pending_cleanup_of(self, user):
        """This user's pending cleanups, as read-only view records. Entries
        of other users and of an unknown owner are never included."""

        with self.lock:
            mine = [(t, m) for t, m in self.cleanup_pending.items() if user is not None and m.get("owner") == user]
        return [{"target_id": t, "host": m.get("host"), "tag": m.get("tag"), "expires": m.get("expires"),
                 "state": self.pending_state(m)} for t, m in sorted(mine)]

    def check_name_availability(self, user, name):
        """Read only, for Add server (UI spec, section 5). None when the name
        looks free; otherwise (kind, expires): "owner_pending", "owner_repair"
        and "owner_active" only for the user's own entry, and "generic" for
        every other collision, whatever it is. reserve_name stays the lock."""

        with self.lock:
            pending = self.cleanup_pending.get(name)
            active = self.temporary.get(name)
            enrolling = name in self.connecting
        if pending is not None:
            if user is not None and pending.get("owner") == user:
                kind = "owner_repair" if self.pending_state(pending) == "needs_repair" else "owner_pending"
                return kind, pending.get("expires")
            return "generic", None
        if active is not None:
            return ("owner_active", None) if active.get("owner") == user else ("generic", None)
        if enrolling or any(t["target_id"] == name for t in self.targets()):
            return "generic", None
        return None

    def intent_allows_retry(self, meta):
        """Round 12: reread the intent right before a retry. An intent that
        exists but cannot be read (permissions, broken JSON) is left intact
        and blocks the retry: it may say the key was already removed, and a
        retry would overwrite it and ask the server again. A readable one
        that says removed turns the retry into a local retirement."""

        tag = meta.get("tag")
        if not enrolment.TAG_RE.fullmatch(tag or ""):
            return False
        try:
            os.lstat(self.cleanup_root() / tag)
        except FileNotFoundError:
            return True  # none yet: mark_cleanup writes it before the server is asked
        except OSError:
            return False  # cannot even tell whether it exists
        record = self.read_cleanup(tag)
        if record is None:
            return False
        if record.get("removed"):
            meta["retire_only"] = True
        return True

    def reread_pending(self, target, placeholder):
        """Round 11: a pending entry whose meta.json could not be read at
        start. Once it can be read (and is the same connection), the real
        record replaces the placeholder; until then it stays reserved."""

        try:
            meta = json.loads((self.temp_dir(target) / "meta.json").read_text())
        except (OSError, ValueError):
            return None
        if not self.valid_meta(meta, target) or (placeholder.get("tag") and meta["tag"] != placeholder["tag"]):
            return None  # still invalid (round 12): stays reserved
        if placeholder.get("retire_only"):
            meta["retire_only"] = True
        with self.lock:
            if self.cleanup_pending.get(target) is not placeholder or placeholder.get("ending"):
                return None
            self.cleanup_pending[target] = meta
        return meta

    def sweep_temporary(self, active_users=None):
        """End temporary access near its expiry, or when its owner has no
        session left (decision 2b: never past the user's session)."""

        self.resume_cleanup()
        now = time.time()
        for target, meta in list(self.temporary.items()):
            ending = now >= meta["expires"] - TEMP_MARGIN
            orphaned = active_users is not None and meta["owner"] not in active_users
            if ending or orphaned:
                self.end_temporary(meta["owner"], target, "expiry" if ending else "session ended", meta["tag"])

    def targets(self):
        """Saved servers only; temporary ones are never in the inventory."""
        if not self.config.inventory.exists():
            return []
        return run.list_targets(self.inventory())

    def host_of(self, target):
        if target in self.temporary:
            return self.temporary[target]["host"]
        for entry in self.targets():
            if entry["target_id"] == target:
                return entry["host"]
        raise run.RunError(f"Unknown server: {target}")

    def target_entry(self, target, user=None):
        """A saved server, or the user's own temporary server (with "temporary": meta)."""

        if not TARGET_RE.fullmatch(target or ""):
            raise ValueError("Invalid server.")
        meta = self.temporary.get(target)
        if meta is not None:
            if user is None or meta["owner"] != user:
                raise KeyError(f"No saved server named {target}.")
            return dict(meta["entry"], temporary=meta)
        for entry in self.targets():
            if entry["target_id"] == target:
                return entry
        raise KeyError(f"No saved server named {target}.")

    def drop_pending_of(self, user):
        """Forget the user's host-key scans awaiting confirmation: a password
        change ends their sessions, so a scan started before it must not be
        confirmed after it (review 2026-12-01)."""
        with self.lock:
            for token in [k for k, v in self.pending.items() if v.get("by") == user]:
                del self.pending[token]

    def lab(self, entry):
        """A lab server: only in testing mode; release has no lab servers."""
        return self.config.testing and bool(entry.get("lab"))

    def catalog(self):
        """[{id, name, description, category, label, draft, panels}] sorted by
        category label, then name. panels: "any" or the panel IDs that own the
        component (its variants' conflicts.panels, as the planner reads them)."""

        out = []
        for cid, definition in load_component_definitions(self.config.definitions_dir).items():
            if not self.config.testing and all(v.support == "draft" for v in definition.variants):
                continue  # release: draft-only components are not offered at all
            owners = [v.conflicts.panels for v in definition.variants]
            panels = "any" if "any" in owners else sorted({p for o in owners for p in o})
            out.append({"id": cid, "name": definition.display_name, "description": definition.description,
                        "category": definition.category,
                        "label": CATEGORY_LABELS.get(definition.category, definition.category),
                        "draft": all(v.support == "draft" for v in definition.variants),
                        "panels": panels})
        return sorted(out, key=lambda a: (a["label"], a["name"].lower()))

    def installed(self, target):
        """(record or None, reason it is unavailable). Cached briefly: each
        read is an SSH login to the server."""

        now = time.monotonic()
        with self.lock:
            cached = self.records.get(target)
        if cached and now - cached[0] < RECORD_TTL:
            return cached[1], None
        try:
            record = run.read_record(target, self.inventory(target), **self.access(target))
        except (run.RunError, OSError, ValueError) as error:
            return None, str(error)
        with self.lock:
            self.records[target] = (now, record)
        return record, None

    def env(self, target=None):
        env = dict(os.environ, DSSA_INVENTORY_FILE=self.inventory(target),
                   DSSA_KNOWN_HOSTS=str(self.config.known_hosts))
        if target in self.temporary:
            env["DSSA_KNOWN_HOSTS"] = self.access(target)["known_hosts"]
            env.pop("DSSA_SSH_KEY", None)
        if self.config.definitions_dir:
            env["DSSA_DEFINITIONS_DIR"] = str(self.config.definitions_dir)
        return env

    def check(self, plan_id, action=None):
        """Preflight. With an action, through the connection it captured, never
        whatever has the name now (Codex review, round 5)."""

        plan_bytes, plan, path = run.load_plan(plan_id)
        target = plan["target"]["target_id"]
        if action is not None:
            host, access = action.host or self.host_of(target), action.access
        else:
            host, access = self.host_of(target), self.access(target)
        keys = known_host_fingerprints(host, **access)
        check = preflight_plan(plan_bytes, keys, definitions_dir=self.config.definitions_dir)
        if self.release_refuses(plan):
            check = {**check, "passed": False, "verification_only": False, "requires_approval": False,
                     "release_refused": True, "issues": [*check["issues"], TESTING_PLAN_REFUSED]}
        return plan_bytes, plan, path, keys, check

    def release_refuses(self, plan):
        """A plan made in testing mode with drafts allowed never runs in a
        release (review 2026-12-01): no approval, no apply."""
        return not self.config.testing and bool(plan.get("allow_draft"))

    # --- operations -------------------------------------------------------------

    def make_plans(self, user, targets, components, operation, all_or_nothing, allow_draft=False):
        if operation not in OPERATIONS:
            raise ValueError("Unknown operation.")
        if not targets or not all(TARGET_RE.fullmatch(t) for t in targets):
            raise ValueError("Choose at least one server.")
        if not components or not all(COMPONENT_RE.fullmatch(c) for c in components):
            raise ValueError("Choose at least one component.")
        if not self.config.testing:
            allow_draft = False
            if set(components) - {a["id"] for a in self.catalog()}:
                raise ValueError("Unknown application.")
        for target in targets:
            self.require_owner(user, target)
        plan_ids = []
        for target in targets:
            # Codex follow-up (2026-11-26): a temporary server's identity is
            # captured before planning and must be unchanged afterwards; the
            # ownership record is written before the plan is stored.
            with self.lock:
                meta = self.temporary.get(target)
                connection = meta["tag"] if meta else None
                if meta is not None and meta["owner"] != user:
                    raise ApprovalError(f"{target} is another user's temporary server.")
                inventory, access = self.inventory(target), self.access(target)
            # Drafts: lab servers only; dssa-run.sh refuses them elsewhere.
            plan_bytes, plan = run.make_plan(target, components, allow_draft and operation == "install",
                                             inventory, operation, all_or_nothing, **access)
            plan_id = plan["plan_id"]
            with self.lock:
                now = self.temporary.get(target)
                if connection is not None and (now is None or now["tag"] != connection or now["owner"] != user):
                    raise ApprovalError(f"Access to {target} ended or changed while planning, so the plan was "
                                        "discarded. Connect again and plan again.")
                if connection is None and now is not None:
                    raise ApprovalError(f"{target} became a temporary server while planning, so the plan was "
                                        "discarded. Plan again.")
                if connection is not None:
                    self.bind_plan(user, plan_id, target, connection)
                try:
                    run.save_plan(plan_bytes)
                except BaseException:
                    if connection is not None:
                        self.unbind_plan(plan_id)
                    raise
            plan_ids.append(plan_id)
            self.audit(user, "plan", target=target, plan_id=plan_id, operation=operation,
                       components=components, **({"connection": connection} if connection else {}))
        return plan_ids

    def make_single_plan(self, user, target, component, operation, allow_draft=False):
        return self.make_app_plan(user, target, [component], operation, allow_draft)

    def make_app_plan(self, user, target, components, operation, allow_draft=False):
        """The catalog's selection (decision A, 2026-11-26): one server, one
        operation and one or more applications, in one plan through the same
        planner as everything else. One approval and one apply cover it."""

        entry = self.target_entry(target, user)
        if operation not in OPERATIONS:
            raise ValueError("Unknown operation.")
        if not components:
            raise ValueError("Choose at least one application.")
        if len(components) > MAX_SELECTED:
            raise ValueError(f"Choose at most {MAX_SELECTED} applications for one plan.")
        known = {a["id"] for a in self.catalog()}
        if any(c not in known for c in components):
            raise ValueError("Unknown application.")
        allow_draft = allow_draft and self.lab(entry) and operation == "install"
        plan_id = self.make_plans(user, [target], list(components), operation, False, allow_draft)[0]
        with self.lock:
            self.records.pop(target, None)
        return plan_id

    def approve(self, user, plan_id, typed):
        """typed: {component: name typed, "_confirm": APPROVE}."""

        with self.bound_action(user, plan_id) as action:
            plan_bytes, plan, _, keys, check = self.check(plan_id, action)
            if check.get("release_refused"):
                raise ApprovalError(TESTING_PLAN_REFUSED)
            if check["verification_only"]:
                return None
            for name, _what, _warnings in risky_steps(plan, include_drafts=True):
                if typed.get(name, "").strip() != name:
                    raise ApprovalError(f"{name} not confirmed; nothing was approved.")
            with self.lock:
                # The host keys above came from this connection's known_hosts.
                self.still_bound(action)
                record = approve_plan(plan_bytes, keys, typed.get("_confirm", "").strip(), operator=user,
                                      definitions_dir=self.config.definitions_dir)
        try:
            self.audit(user, "approve", plan_id=plan_id, target=plan["target"]["target_id"])
        except OSError as error:
            raise ApprovalError(f"The plan was approved, but the web UI audit log could not be written "
                                f"({error}). The approval is recorded and has not been used.") from None
        return record

    def share_env(self, user, plan_id, plan, action):
        """The run's environment, with a one-use Secret Share public key when
        this plan installs a panel whose password DSSA shares (aaPanel,
        CyberPanel). The owner is the user who applies it: on a temporary
        connection that must be the plan's recorded owner; on a saved server
        it is the approver (start_apply refuses anyone else). Any problem
        here only means no link: the root-only file stays."""

        panel = next((p for p in secret_share.PANELS if p in plan.get("runnable", [])), None)
        if panel is None:
            return action.env
        if action.tag is not None:
            owner = self.plan_owners.get(plan_id) or {}
            if owner.get("owner") != user or owner.get("connection") != action.tag:
                return action.env
        try:
            public = self.shares.prepare(plan_id, user, action.tag, action.target, panel)
        except Exception:  # never block the install over the share
            public = None
        return dict(action.env, DSSA_SHARE_PUBKEY_FILE=str(public)) if public else action.env

    def retire_share(self, plan_id):
        try:
            self.shares.retire(plan_id)
        except Exception:
            pass

    def start_share(self, user, plan_id, target, job):
        """After the run: make the share in the background, so temporary-key
        cleanup is never delayed. The encrypted password leaves memory."""

        outcome = getattr(job, "outcome", None)
        private = getattr(outcome, "private", None) or {}
        blob = private.pop(secret_share.PRIVATE_FILE, None)
        if blob is None:
            self.retire_share(plan_id)  # nothing came back: the key is retired
            return None

        def share():
            try:
                state = self.shares.complete(plan_id, blob)
            except Exception:
                state = "failed"
            try:
                self.audit(user, "secret_share", plan_id=plan_id, target=target, state=state)
            except OSError:
                pass

        thread = threading.Thread(target=share, daemon=True)
        thread.start()
        return thread

    def share_connections(self, user, plan):
        """Connections the link's recorded owner may choose for a new link
        (no plan is rebound): a saved server, or one of the owner's own
        temporary connections that stays valid for a while, whose pinned
        host key is the plan's. A matching key alone is not enough: the
        connection's owner and validity are checked too, here and again
        right before the run (verify_share_connection)."""

        key = plan["target"]["host_key_sha256"]
        now = time.time()
        with self.lock:
            temporary = [dict(m) for m in self.temporary.values()
                         if m.get("owner") == user and not m.get("ending") and m.get("tag") and m.get("target_id")
                         and isinstance(m.get("expires"), (int, float)) and m["expires"] - now >= TEMP_MARGIN]
        out = []
        for entry in self.targets():
            target = entry["target_id"]
            if target not in self.temporary and key in self.listed_keys(target):
                out.append({"id": f"saved:{target}", "target": target, "tag": None,
                            "label": f"{target} (saved server)"})
        for meta in temporary:
            if key in self.listed_keys(meta["target_id"]):
                ends = time.strftime("%H:%M UTC", time.gmtime(meta["expires"]))
                out.append({"id": f"temp:{meta['tag']}", "target": meta["target_id"], "tag": meta["tag"],
                            "label": f"{meta['target_id']} (this setup only, access ends {ends})"})
        return out

    def share_pin_location(self, target):
        """The same explicit known_hosts and host:port identity for listing
        and authorization; never substitute another server's default pin."""
        meta = self.temporary.get(target)
        entry = meta.get("entry", {}) if meta else next(
            (e for e in self.targets() if e["target_id"] == target), {})
        host = self.host_of(target)
        port = int(entry.get("port", 22))
        if not 1 <= port <= 65535:
            raise ValueError("Invalid SSH port.")
        identity = host if port == 22 else f"[{host}]:{port}"
        path = self.access(target).get("known_hosts") or str(self.config.known_hosts)
        return identity, path

    def listed_keys(self, target):
        """Offline listing only; pinned_keys authorizes with ssh-keygen."""
        try:
            host, path = self.share_pin_location(target)
            return known_hosts_fingerprints(path, host)
        except (run.RunError, KeyError, TypeError, ValueError, OSError):
            return set()

    def pinned_keys(self, target):
        try:
            host, path = self.share_pin_location(target)
            return known_host_fingerprints(host, known_hosts=path)
        except (run.RunError, KeyError, TypeError, OSError, ValueError, subprocess.SubprocessError):
            return set()

    def verify_share_connection(self, user, plan, choice):
        """Ownership, current validity and pinning of the chosen connection.
        Callers hold self.lock; refuses with ApprovalError."""

        target, tag = choice["target"], choice["tag"]
        meta = self.temporary.get(target)
        if tag is None:
            if meta is not None or not any(e["target_id"] == target for e in self.targets()):
                raise ApprovalError(f"{target} is no longer a saved server; choose another connection.")
        else:
            if (meta is None or meta.get("tag") != tag or meta.get("owner") != user or meta.get("ending")):
                raise ApprovalError("That connection has ended or is not yours; connect again and choose it.")
            if meta["expires"] - time.time() < TEMP_MARGIN:
                raise ApprovalError(f"Access to {target} ends in under {TEMP_MARGIN // 60} minutes; "
                                    "connect again for a new link.")
        if plan["target"]["host_key_sha256"] not in self.pinned_keys(target):
            raise ApprovalError(f"The host key pinned for {target} is not the one this panel was installed "
                                "on, so nothing was read there.")

    def start_reshare(self, user, plan_id, connection):
        """The recorded owner's new password link (the earlier one failed,
        expired or is used up), through a connection the owner chose now:
        the server seals the panel's stored password again (never a new
        one). The original plan keeps its owner and binding; the chosen
        connection is held against cleanup from here until the run ends."""

        if not secret_share.PLAN_ID_RE.fullmatch(plan_id):
            raise ValueError("Invalid plan ID.")
        if self.shares.for_owner(plan_id, user) is None:
            raise ApprovalError("Only the user who installed the panel can make a new password link.")
        _, plan, _ = run.load_plan(plan_id)
        if not self.may_see(user, plan["target"]["target_id"], plan_id=plan_id) and \
                (self.plan_owners.get(plan_id) or {}).get("owner") != user:
            raise ApprovalError("Only the user who installed the panel can make a new password link.")
        choice = next((c for c in self.share_connections(user, plan) if c["id"] == connection), None)
        if choice is None:
            raise ApprovalError("Choose one of your current connections to this server for the new link.")
        target, key = choice["target"], plan["target"]["host_key_sha256"]
        with self.lock:
            self.verify_share_connection(user, plan, choice)
            self.actions[target] = self.actions.get(target, 0) + 1  # held: access cannot end
        renewed = False
        try:
            try:
                public = self.shares.renew(plan_id, user, choice["tag"], self.shares.still_available)
            except ValueError as error:
                raise ApprovalError(str(error)) from None
            renewed = True
            env = dict(self.env(target), DSSA_SHARE_PUBKEY_FILE=str(public))
            with self.lock:
                job = None
                try:
                    # Again, right before the run: still the owner's, valid and pinned.
                    self.verify_share_connection(user, plan, choice)
                    job = Job("share", ["bash", str(run.RUN_SCRIPT), "share", target, plan_id, key], env,
                              plan_id, target, user,
                              lambda job: self.start_share(user, plan_id, target, job))
                    self.audit(user, "secret_share_renew", plan_id=plan_id, target=target, job=job.id,
                               **({"connection": choice["tag"]} if choice["tag"] else {}))
                except ApprovalError:
                    self.shares.retire(plan_id, "not_started")
                    raise
                except Exception as error:
                    self.shares.retire(plan_id, "not_started")
                    raise self.start_failed(user, "share", plan_id, target, job and job.id, error, None,
                                            False, "preparing the run") from None
                try:
                    return self.jobs.start(job)  # the running job holds the connection from here
                except JobStartError as error:
                    self.shares.retire(plan_id, "not_started")
                    raise self.start_failed(user, "share", plan_id, target, job.id, error, None,
                                            error.launched, "starting the run", error.stopped) from None
        except BaseException:
            if renewed:
                try:
                    self.shares.retire(plan_id, "not_started")  # never a usable key left behind
                except Exception:
                    pass
            raise
        finally:
            with self.lock:
                left = self.actions.get(target, 1) - 1
                if left:
                    self.actions[target] = left
                else:
                    self.actions.pop(target, None)

    def install_owner(self, plan_id):
        """Who installed a plan's panel: its share record's owner, else the
        user who approved the plan (the only one allowed to apply it)."""
        return self.shares.owner_of(plan_id) or approver(plan_id)

    def panel_awaiting_access(self, plan_id, plan):
        """The panel this plan's saved run installed without a published,
        verified login (its access step did not run or did not finish), or
        None. Read from this machine only."""
        saved = run.runs_dir() / plan_id / "summary.json"
        if saved.is_symlink() or not saved.is_file():
            return None
        try:
            data = json.loads(saved.read_bytes()[:SAVED_SUMMARY_LIMIT + 1])
        except (OSError, ValueError, RecursionError):
            return None
        known = {s.get("component") for s in plan.get("steps", []) if isinstance(s, dict)}
        for entry in data.get("results", []) if isinstance(data, dict) else []:
            if (isinstance(entry, dict) and entry.get("component") in PANEL_ACCESS
                    and entry["component"] in known and entry.get("outcome") == "installed"
                    and not isinstance(entry.get("access"), dict)):
                return entry["component"]
        return None

    def start_access(self, user, plan_id, connection):
        """The install owner's "Set up panel access": run the panel's access
        step on the panel this plan installed (login set through the vendor's
        tool and verified), record the login in the run report and make the
        owner's password link, through a connection chosen now. Same owner,
        connection and hold rules as a new password link."""

        if not secret_share.PLAN_ID_RE.fullmatch(plan_id):
            raise ValueError("Invalid plan ID.")
        if self.install_owner(plan_id) != user:
            raise ApprovalError("Only the user who installed the panel can set up its access.")
        _, plan, _ = run.load_plan(plan_id)
        panel = self.panel_awaiting_access(plan_id, plan)
        if panel is None:
            raise ApprovalError("This plan's report has no installed panel waiting for its access to be set up.")
        choice = next((c for c in self.share_connections(user, plan) if c["id"] == connection), None)
        if choice is None:
            raise ApprovalError("Choose one of your current connections to this server.")
        target, key = choice["target"], plan["target"]["host_key_sha256"]
        with self.lock:
            self.verify_share_connection(user, plan, choice)
            self.actions[target] = self.actions.get(target, 0) + 1  # held: access cannot end
        keyed = False
        try:
            try:
                public = self.shares.begin_access(plan_id, user, choice["tag"], target, panel,
                                                  self.shares.still_available)
            except ValueError as error:
                raise ApprovalError(str(error)) from None
            keyed = True
            env = dict(self.env(target), DSSA_SHARE_PUBKEY_FILE=str(public))
            with self.lock:
                job = None
                try:
                    self.verify_share_connection(user, plan, choice)  # again, right before the run
                    job = Job("access", ["bash", str(run.RUN_SCRIPT), "access", target, plan_id, key], env,
                              plan_id, target, user,
                              lambda job: self.start_share(user, plan_id, target, job))
                    self.audit(user, "panel_access_setup", plan_id=plan_id, target=target, job=job.id,
                               panel=panel, **({"connection": choice["tag"]} if choice["tag"] else {}))
                except ApprovalError:
                    self.shares.retire(plan_id, "not_started")
                    raise
                except Exception as error:
                    self.shares.retire(plan_id, "not_started")
                    raise self.start_failed(user, "access", plan_id, target, job and job.id, error, None,
                                            False, "preparing the run") from None
                try:
                    return self.jobs.start(job)  # the running job holds the connection from here
                except JobStartError as error:
                    self.shares.retire(plan_id, "not_started")
                    raise self.start_failed(user, "access", plan_id, target, job.id, error, None,
                                            error.launched, "starting the run", error.stopped) from None
        except BaseException:
            if keyed:
                try:
                    self.shares.retire(plan_id, "not_started")
                except Exception:
                    pass
            raise
        finally:
            with self.lock:
                left = self.actions.get(target, 1) - 1
                if left:
                    self.actions[target] = left
                else:
                    self.actions.pop(target, None)

    def may_see_job(self, user, job):
        """A run's visibility, as may_see, except that a password-link run
        (kind "share") or panel-access run (kind "access") is only its
        starter's, even on a saved server."""
        if getattr(job, "kind", None) in ("share", "access") and job.user != user:
            return False
        return self.may_see(user, job.target, job.plan_id, job.user)

    def start_apply(self, user, plan_id, on_finish=None):
        """Like main.step_apply: log in first, then use the approval, then run."""

        with self.bound_action(user, plan_id) as action:
            target = action.target
            plan_bytes, plan, path, keys, check = self.check(plan_id, action)
            if check.get("release_refused"):
                raise ApprovalError(f"Apply refused: {TESTING_PLAN_REFUSED}")
            if not check["passed"] and not check["requires_approval"]:
                raise ApprovalError("Apply refused: the plan failed its checks.", check["issues"])
            if not check["verification_only"]:
                # Decision 3b (2026-11-25): only the user who approved may apply.
                # Checked before logging in, so a refusal leaves the approval unused.
                by = approver(plan_id)
                if by is not None and by != user:
                    raise ApprovalError(f"Apply refused: {by} approved this plan, so only {by} can apply it. "
                                        "The approval was not used.")
                with self.lock:
                    self.still_bound(action)  # the preflight read this connection's known_hosts
                if run.check_login(target, plan["target"]["host_key_sha256"], action.inventory,
                                   **action.access) != 0:
                    raise ApprovalError("Apply refused: cannot log in to the server. The approval was not used.")
            # Same connection still, then claim the approval and start the job
            # together: nothing can end or replace it in between.
            with self.lock:
                self.still_bound(action)
                used = False
                kind = "verify" if check["verification_only"] else "apply"
                if not check["verification_only"]:
                    used = self.claim_approval(user, plan_id, target, keys)
                job = None
                try:
                    if used:
                        path = default_state_dir() / "approvals" / plan_id / "plan.json"
                        plan_bytes = path.read_bytes()
                    digest = "sha256:" + hashlib.sha256(plan_bytes).hexdigest()
                    env = self.share_env(user, plan_id, plan, action) if kind == "apply" else action.env
                    then = on_finish

                    def on_finish(job, then=then):
                        if then:
                            then(job)
                        try:  # the owner's password link, saved servers and temporary alike
                            self.start_share(user, plan_id, target, job)
                        except Exception:  # never in the way of key cleanup
                            pass
                        # Item 2: a successful run ends temporary access; after a failure it
                        # stays (until the window ends) so Report and Resume rollback still work.
                        if action.tag is not None and job.code == 0:
                            threading.Thread(target=self.end_temporary,
                                             args=(user, target, "run finished", action.tag),
                                             daemon=True).start()
                    job = Job("apply", ["bash", str(run.RUN_SCRIPT), "apply", target, str(path), digest],
                              env, plan_id, target, user, on_finish)
                    # No audit line, no run: a failure here starts nothing.
                    self.audit(user, "apply", plan_id=plan_id, target=target, job=job.id)
                except Exception as error:
                    self.retire_share(plan_id)
                    raise self.start_failed(user, kind, plan_id, target, job and job.id, error, used,
                                            False, "preparing the run") from None
                try:
                    return self.jobs.start(job)
                except JobStartError as error:
                    self.retire_share(plan_id)
                    # The job is finished (exit 127), so it blocks no cleanup.
                    # A consumed approval stays used: single use is kept.
                    raise self.start_failed(user, kind, plan_id, target, job.id, error, used,
                                            error.launched, "starting the run", error.stopped) from None

    def approval_consumed(self, plan_id):
        """(True, None) when the single-use marker exists, (False, None) when
        it is absent, (None, error) when it cannot be read (round 7: an
        unreadable marker is never taken for an absent one)."""

        try:
            os.lstat(default_state_dir() / "approvals" / plan_id / "consumed")
            return True, None
        except FileNotFoundError:
            return False, None
        except OSError as error:
            return None, error

    def claim_approval(self, user, plan_id, target, keys):
        """Use the approval once; True when it was used for this run.

        Round 7: consume_approval writes its marker, then audits; that audit
        can fail with ApprovalError (or anything else) after the marker is
        written. Round 8: such failures carry approval_consumed = True; any
        other ApprovalError is a refusal and is passed on unchanged. For other
        errors the marker is read before and after the call. On any doubt
        the approval counts as used, the marker is never removed, and no job
        starts."""

        before, unreadable = self.approval_consumed(plan_id)
        if before is None:
            raise self.start_failed(user, "apply", plan_id, target, None,
                                    f"its single-use marker cannot be read: {unreadable}", False, False,
                                    "checking the approval") from None
        try:
            consume_approval(plan_id, keys, definitions_dir=self.config.definitions_dir,
                             expected_operator=user)
        except Exception as error:
            after, unreadable = self.approval_consumed(plan_id)
            if getattr(error, "approval_consumed", False):
                used = True  # this call wrote the marker, then failed (its audit, say)
            elif isinstance(error, ApprovalError):
                # Round 8: refused before or at the marker (not valid, another
                # approver, already used, a concurrent consumer that won):
                # this call used nothing, so the refusal is passed on as it is.
                raise
            elif before or after is False:
                used = bool(before)
            else:
                used = after  # True: written (by this call or another); None: unknown, treated as used
            detail = str(error) if unreadable is None else f"{error}; the marker cannot be read: {unreadable}"
            raise self.start_failed(user, "apply", plan_id, target, None, detail, used, False,
                                    "claiming the approval") from None
        return True

    def start_failed(self, user, kind, plan_id, target, job_id, error, used, launched, stage, stopped=None):
        """Audit a run that did not start cleanly and return the error to show.

        Round 6: says whether the approval was used (True, False or unknown)
        and whether anything may have run: nothing when the process was never
        launched, uncertain when it was launched and then stopped."""

        what = {"apply": "run", "verify": "verification run", "report": "report",
                "resume": "resume rollback"}[kind]
        if launched:
            # Round 7: "stopped" only when DSSA saw the process exit.
            outcome = (f"The {what} was started, but DSSA could not follow it and "
                       + ("stopped it" if stopped else "could not confirm that it stopped")
                       + f" ({error}). Part of it may have run on the server: open Report to see "
                       "the server's state.")
        else:
            outcome = (f"The {what} could not start ({error})." if stage == "starting the run" else
                       f"The {what} was not started: {stage} failed ({error}).") + " Nothing ran on the server."
        if kind != "apply":
            approval = " Try again." if not launched else ""
        elif used is None:
            approval = " DSSA could not tell whether the approval was used; treat it as used and make a new plan."
        elif used:
            approval = " The approval was used and cannot be used again; make a new plan to try again."
        else:
            approval = " The approval was not used; you can try again."
        try:
            self.audit(user, f"{'apply' if kind == 'verify' else kind}_start_failed", plan_id=plan_id,
                       target=target, job=job_id,
                       stage=stage, launched=bool(launched), error=str(error),
                       **({"stopped": bool(stopped)} if launched else {}),
                       **({"approval_used": used} if kind == "apply" else {}))
            logged = ""
        except Exception as audit_error:
            logged = f" This failure could not be written to the audit log either ({audit_error})."
        return ApprovalError(outcome + approval + logged)

    def start_remote(self, user, kind, plan_id):
        with self.bound_action(user, plan_id) as action:
            target, key = action.target, action.plan["target"]["host_key_sha256"]
            command = "report" if kind == "report" else "resume-rollback"
            with self.lock:
                self.still_bound(action)
                job = None
                try:
                    job = Job(kind, ["bash", str(run.RUN_SCRIPT), command, target, plan_id, key],
                              action.env, plan_id, target, user)
                    self.audit(user, kind, plan_id=plan_id, target=target, job=job.id)
                except Exception as error:
                    raise self.start_failed(user, kind, plan_id, target, job and job.id, error, None,
                                            False, "preparing the run") from None
                try:
                    return self.jobs.start(job)
                except JobStartError as error:
                    raise self.start_failed(user, kind, plan_id, target, job.id, error, None,
                                            error.launched, "starting the run", error.stopped) from None

    # --- batches (decision 7) -------------------------------------------------

    def new_batch(self, user, plan_ids):
        batch_id = secrets.token_hex(8)
        with self.lock:
            self.batches[batch_id] = {"plans": plan_ids, "user": user, "jobs": [], "state": "planned"}
        return batch_id

    def approve_batch(self, user, batch_id, typed):
        batch = self.batches[batch_id]
        for plan_id in batch["plans"]:
            self.approve(user, plan_id, typed)
        batch["state"] = "approved"

    def apply_batch(self, user, batch_id):
        batch = self.batches[batch_id]
        if batch["state"] != "approved":
            raise ApprovalError("Approve the batch first.")
        batch["state"] = "running"
        self._next_in_batch(user, batch_id, 0)

    def _next_in_batch(self, user, batch_id, index):
        batch = self.batches[batch_id]
        if index >= len(batch["plans"]):
            batch["state"] = "finished"
            return

        def done(job):
            if job.code == 0:
                self._next_in_batch(user, batch_id, index + 1)
            else:
                batch["state"] = f"stopped at {job.target} (exit {job.code}); the rest were not started"

        try:
            job = self.start_apply(user, batch["plans"][index], on_finish=done)
            batch["jobs"].append(job.id)
        except (ApprovalError, run.RunError, OSError) as error:
            batch["state"] = f"stopped before {batch['plans'][index][:8]}: {error}"


# --- HTTP ---------------------------------------------------------------------------

def page(title, body, session=None):
    nav = ""
    if session:
        nav = (f'<nav aria-label="Workspace"><a href="/">Workspace</a> <a href="/servers">Saved servers</a> '
               f'<a href="/servers/add">Add server</a> <a href="/jobs">Runs</a> <span class="user">{esc(session["user"])}</span> '
               f'<a href="{account_view.PATH}">Change password</a>'
               f'<form method="post" action="/logout" class="inline">{csrf(session)}'
               f'<button>Log out</button></form></nav>')
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>{esc(title)} · DSSA</title><link rel="stylesheet" href="/static/style.css">'
            f'<script src="/static/app.js" defer></script></head>'
            f'<body>{nav}<main><h1>{esc(title)}</h1>{body}</main>'
            f'<footer class="hint">DSSA {esc(VERSION)}</footer></body></html>')


def search_text(app):
    return " ".join((app["id"], app["name"], app["label"], app["description"])).lower()


def managed_by(catalog, recorded):
    """{component: panel names} for components a recorded control panel owns.
    Only panels in DSSA's install record are known here; the planner also
    detects panels installed some other way."""

    names = {a["id"]: a["name"] for a in catalog}
    panels = [a["id"] for a in catalog if a["category"] == "control_panel" and a["id"] in recorded]
    out = {}
    for app in catalog:
        if app["category"] == "control_panel" or not panels:
            continue
        owners = panels if app["panels"] == "any" else [p for p in panels if p in app["panels"]]
        if owners:
            out[app["id"]] = ", ".join(names[p] for p in owners)
    return out


REVIEWED_BOX = ('<label class="choice"><input type="checkbox" name="reviewed" value="1" required> '
                'I reviewed the target, operation and warnings.</label>')


def approver(plan_id):
    """Who approved the plan in the web UI, or None (decision 3b)."""

    try:
        record = json.loads((default_state_dir() / "approvals" / plan_id / "approval.json").read_text())
    except (OSError, ValueError):
        return None
    return record.get("approved_by")


def csrf(session):
    return f'<input type="hidden" name="csrf" value="{esc(session["csrf"])}">'


RELEASE_UNAVAILABLE = "Not available for this OS in this release."
TESTING_PLAN_REFUSED = "This plan was made in testing mode and cannot run in this release. Make a new plan."


def shown_step(step, release):
    """(action, variant, reasons) as displayed. In a release a draft step
    (testing only) is shown as not available, without draft wording; the
    stored plan is unchanged and holds it as before."""

    if release and step.get("support") == "draft":
        return "BLOCKED", None, [RELEASE_UNAVAILABLE]
    return step["action"], step["variant_id"], step["reasons"]


def plan_table(plan, release=False):
    rows = []
    for step in plan["steps"]:
        action, variant, shown = shown_step(step, release)
        reasons = "".join(f"<li>{esc(r)}</li>" for r in shown)
        rows.append(f'<tr class="a-{esc(action.lower())}"><td>{esc(step["component"])}</td>'
                    f'<td>{esc(action)}</td><td>{esc(variant or "-")}</td>'
                    f'<td><ul>{reasons}</ul></td></tr>')
    mode = " · ALL OR NOTHING" if plan.get("all_or_nothing") else ""
    return (f'<p>Plan <code>{esc(plan["plan_id"])}</code> on <b>{esc(plan["target"]["target_id"])}</b> '
            f'({esc(plan["package_manager"])}) · {esc(plan["operation"].upper())}{mode} · '
            f'host key <code>{esc(plan["target"]["host_key_sha256"])}</code> · created {esc(plan["created_at"])}</p>'
            f'<table><tr><th>Component</th><th>Action</th><th>Variant</th><th>Reasons</th></tr>{"".join(rows)}</table>')


def plan_summary(plan, release=False):
    """The plan page's summary and table: Changes leaves out SKIP steps,
    which are only verified (lab finding, web UI pass 1 step 9)."""

    runnable = plan.get("runnable", [])
    held = [s["component"] for s in plan["steps"] if s["component"] not in runnable]
    skipped = [s["component"] for s in plan["steps"] if s["component"] in runnable and s["action"] == "SKIP"]
    changes = [c for c in runnable if c not in skipped]
    return (f'<dl class="meta"><div><dt>Server</dt><dd>{esc(plan["target"]["target_id"])}</dd></div>'
            f'<div><dt>Operation</dt><dd>{esc(plan["operation"])}</dd></div>'
            f'<div><dt>Changes</dt><dd>{esc(", ".join(changes) or "nothing")}</dd></div>'
            + (f'<div><dt>Verified only</dt><dd>{esc(", ".join(skipped))}</dd></div>' if skipped else "")
            + f'<div><dt>Held or blocked</dt><dd>{esc(", ".join(held) or "none")}</dd></div></dl>'
            + plan_table(plan, release))


def already_run(plan_id):
    """The saved result of a plan that ran, or "" (read from this machine)."""

    return plan_view.render_already_run(already_run_summary(plan_id))


already_run_summary = plan_view.already_run_summary


SAVED_STATUSES = {"completed", "partial", "needs_review", "refused"}
SAVED_OUTCOMES = {"installed", "verified", "removed", "updated", "adopted", "held", "drift_skipped",
                  "error", "failed_rolled_back", "rollback_incomplete", "verification_failed",
                  "not_attempted", "undone_all_or_nothing"}
SAVED_AT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
SAVED_SUMMARY_LIMIT = 1 << 20


PANEL_PASSWORD_FILE = {"aapanel": "/root/.dssa/aapanel-password", "cyberpanel": "/root/.dssa/cyberpanel-password"}


def known_hosts_fingerprints(path, host):
    """SHA256 fingerprints of the keys a known_hosts file pins for host,
    plain or hashed (|1|salt|hash) entries; markers (@revoked,
    @cert-authority), patterns and malformed lines are not pins."""

    out = set()
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            lines = handle.read(1 << 20).splitlines()
    except OSError:
        return out
    for line in lines:
        parts = line.split()
        if len(parts) < 3 or parts[0].startswith(("#", "@")):
            continue
        names, blob = parts[0], parts[2]
        if names.startswith("|1|"):
            try:
                _, _, salt, digest = names.split("|", 3)
                expected = hmac.new(base64.b64decode(salt), host.encode(), hashlib.sha1).digest()
                matched = hmac.compare_digest(base64.b64decode(digest), expected)
            except (ValueError, binascii.Error):
                matched = False
        else:
            matched = host in names.split(",")
        if not matched:
            continue
        try:
            raw = base64.b64decode(blob, validate=True)
        except (ValueError, binascii.Error):
            continue
        out.add("SHA256:" + base64.b64encode(hashlib.sha256(raw).digest()).decode().rstrip("="))
    return out


def share_when(expires):
    """A stored expiry (milliseconds) as UTC text, or None."""
    if not secret_share.valid_expiry(expires):
        return None
    try:
        return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(expires // 1000))
    except (OverflowError, OSError, ValueError):
        return None


def share_html(share, recovery=None, panel="aapanel"):
    """The owner's Secret Share link and its expiry and reveal limit, or why
    there is none, and the owner's recovery action (fixed texts).

    share: the owner's record (None for anyone else). recovery: None, or
    {"csrf": hidden field, "plan_id": ..., "connections": [{"id", "label"}]}
    (the owner's eligible connections); offered only with a record, so only
    to the recorded owner."""

    path = PANEL_PASSWORD_FILE.get(panel, PANEL_PASSWORD_FILE["aapanel"])
    fallback = f'The password is also stored root-only in <code>{esc(path)}</code> on the server.'
    if not isinstance(share, dict):
        return f'<p>{fallback}</p>'
    state = secret_share.ShareStore.status(share)
    link, when = share.get("link"), share_when(share.get("expires_at"))

    def recover(label):
        if not recovery:
            return ""
        choices = recovery.get("connections") or []
        if not choices:
            return ('<p class="hint">To make a new link, connect to this server again (Add server; '
                    '"this setup only" is enough). Your connection is offered here once its host key is the '
                    'one this panel was installed on.</p>')
        options = "".join(f'<option value="{esc(c["id"])}">{esc(c["label"])}</option>' for c in choices)
        return (f'<form method="post" action="/plans/{esc(recovery["plan_id"])}/share" class="inline">'
                f'{recovery["csrf"]}<label>Through <select name="connection" required>{options}</select></label> '
                f'<button>{esc(label)}</button></form>'
                '<p class="hint">DSSA reads the stored password on the server again and makes a new link with '
                'the same limits. It does not change the panel password.</p>')

    if state == "ready" and isinstance(link, str) and secret_share.LINK_RE.fullmatch(link) and when:
        return (f'<div class="secret-share"><p><b>Password link</b> (Secret Share, only for you): '
                f'<input readonly value="{esc(link)}" aria-label="Secret Share password link"></p>'
                f'<dl class="meta"><div><dt>Expires</dt><dd>{esc(when)}</dd></div>'
                f'<div><dt>Reveal limit</dt><dd>{secret_share.REVEAL_LIMIT} reveals</dd></div></dl>'
                f'<p>Anyone with this link can read the password until it expires or its reveals are used, '
                f'so share it only with the person who needs it.</p><p>{fallback}</p>'
                f'{recover("The link no longer opens? Make a new password link")}</div>')
    if state == "expired":
        return (f'<div class="secret-share"><p class="warn" role="status">The password link expired'
                f'{" on " + esc(when) if when else ""}.</p><p>{fallback}</p>'
                f'{recover("Make a new password link")}</div>')
    if state == "pending":
        return (f'<div class="secret-share"><p role="status">The password link is being made; reload this page '
                f'in a moment.</p><p>{fallback}</p></div>')
    reason = secret_share.FAILURES.get(share.get("reason")) or "No password link was created."
    return (f'<div class="secret-share"><p class="warn" role="status">{esc(reason)}</p><p>{fallback}</p>'
            f'{recover("Make a new password link")}</div>')


def aapanel_access_html(entry, host, share=None, recovery=None):
    """aaPanel's verified HTTPS login (vendor-selected port, /aapanel, user
    aapanel). Kept for callers of the earlier name."""
    return panel_access_html("aapanel", entry, host, share, recovery)


# What each panel's published login must be, exactly (anything else is not shown).
PANEL_ACCESS = {
    "aapanel": {"title": "aaPanel login", "path": "/aapanel", "username": "aapanel", "port": None,
                "checked": "entrance, username and HTTPS page"},
    "cyberpanel": {"title": "CyberPanel login", "path": "/", "username": "admin", "port": 8090,
                   "checked": "administrator account and a sign-in over HTTPS"},
}


def panel_access_html(panel, entry, host, share=None, recovery=None):
    """A panel's verified HTTPS login from a saved result: shown only when
    the panel was installed by that run and every field is exactly what
    DSSA sets. Never the password: it stays root-only on the server."""

    spec = PANEL_ACCESS.get(panel)
    access = entry.get("access")
    if spec is None or entry.get("outcome") != "installed" or not isinstance(access, dict):
        return ""
    port = access.get("port")
    if (access.get("scheme") != "https" or access.get("path") != spec["path"]
            or access.get("username") != spec["username"] or type(port) is not int or not 1 <= port <= 65535
            or (spec["port"] is not None and port != spec["port"])):
        return ""
    address = host if host else "SERVER-ADDRESS"
    note = "" if host else " Replace SERVER-ADDRESS with the address you connected to."
    return (f'<div class="panel-access"><h3>{esc(spec["title"])}</h3><dl class="meta">'
            f'<div><dt>URL</dt><dd><code>https://{esc(address)}:{port}{esc(spec["path"])}</code></dd></div>'
            f'<div><dt>Username</dt><dd><code>{esc(spec["username"])}</code></dd></div></dl>'
            f'<p>Verified on the server after install ({esc(spec["checked"])}).{esc(note)} '
            f'The password itself is never shown on this page.</p>{share_html(share, recovery, panel)}</div>')


def saved_run_report(plan_id, plan, host=None, share=None, recovery=None):
    """The Saved run report for an authorized reader of a historical plan:
    read from this machine only (no SSH, no job). Only known statuses and
    outcomes, for components in the plan, are shown; anything else is
    reported as unreadable rather than echoed. host: the plan's own
    connection address, for aaPanel's login URL."""

    heading = '<section class="saved-report"><h2>Saved run report</h2>'
    saved = run.runs_dir() / plan_id / "summary.json"
    if saved.is_symlink() or not saved.is_file():
        return heading + '<p>No saved run report for this plan on this machine.</p></section>'
    unreadable = heading + '<p class="warn">The saved run report could not be read.</p></section>'
    try:
        with saved.open("rb") as report:
            data = report.read(SAVED_SUMMARY_LIMIT + 1)
        if len(data) > SAVED_SUMMARY_LIMIT:
            return unreadable
        summary = json.loads(data.decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return unreadable
    if not isinstance(summary, dict) or not isinstance(summary.get("results", []), list):
        return unreadable
    status = summary.get("status")
    status = status if isinstance(status, str) and status in SAVED_STATUSES else "unrecognised"
    at = summary.get("finished_at")
    known = {s.get("component") for s in plan.get("steps", []) if isinstance(s, dict)}
    rows, extras = [], []
    for entry in summary.get("results", []):
        component = entry.get("component") if isinstance(entry, dict) else None
        if not isinstance(component, str) or component not in known:
            continue
        outcome = entry.get("outcome")
        outcome = outcome if isinstance(outcome, str) and outcome in SAVED_OUTCOMES else "unrecognised"
        rows.append(f'<tr><td>{esc(component)}</td><td>{esc(outcome)}</td></tr>')
        if component in PANEL_ACCESS:
            extras.append(panel_access_html(component, entry, host, share, recovery))
    finished = (f' · finished {esc(at)}' if isinstance(at, str) and SAVED_AT_RE.fullmatch(at) else "")
    table = (f'<table><tr><th>Component</th><th>Outcome</th></tr>{"".join(rows)}</table>' if rows
             else '<p>No component results were saved.</p>')
    return (heading + f'<p>Status <b>{esc(status)}</b>{finished}. Read from this machine; '
            f'the server was not contacted.</p>{table}{"".join(extras)}</section>')


def confirm_fields(plan):
    out = []
    for name, what, warnings in risky_steps(plan, include_drafts=True):
        notes = "".join(f'<p class="warn">{esc(w)}</p>' for w in warnings)
        out.append(f'{notes}<label>Type <b>{esc(name)}</b> to {esc(what)}: '
                   f'<input name="name_{esc(name)}" autocomplete="off" required></label>')
    return "".join(out)


class Handler(BaseHTTPRequestHandler):
    app = None
    secure = True
    server_version = "DSSA"
    sys_version = ""

    # --- plumbing ---------------------------------------------------------------

    def log_message(self, fmt, *args):  # no request bodies or query strings in logs
        pass

    def _headers(self, status, ctype="text/html; charset=utf-8", extra=()):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; "
                         "connect-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if self.secure:
            self.send_header("Strict-Transport-Security", "max-age=31536000")
        for key, value in extra:
            self.send_header(key, value)
        self.end_headers()

    def send_html(self, body, status=HTTPStatus.OK, extra=()):
        data = body.encode()
        self._headers(status, extra=extra)
        self.wfile.write(data)

    def send_json(self, value, status=HTTPStatus.OK):
        self._headers(status, "application/json")
        self.wfile.write(json.dumps(value).encode())

    def redirect(self, where, extra=()):
        self._headers(HTTPStatus.SEE_OTHER, extra=[("Location", where), *extra])

    def session(self):
        cookie = SimpleCookie(self.headers.get("Cookie", ""))
        token = cookie[COOKIE].value if COOKIE in cookie else None
        return token, self.app.sessions.get(token)

    def form(self):
        """Last value per field; self.fields keeps every value (checkbox lists)."""

        length = int(self.headers.get("Content-Length") or 0)
        if length > 64 * 1024:
            raise ValueError("Request too large.")
        self.fields = urllib.parse.parse_qs(self.rfile.read(length).decode(), keep_blank_values=True)
        return {k: v[-1] for k, v in self.fields.items()}

    def fail(self, session, error, back="/", status=HTTPStatus.BAD_REQUEST):
        issues = "".join(f"<li>{esc(i)}</li>" for i in getattr(error, "issues", []) if str(i) != str(error))
        self.send_html(page("Not done", f'<p class="error" role="alert">{esc(error)}</p><ul>{issues}</ul>'
                                        f'<p><a href="{esc(back)}">Back</a></p>', session),
                       status)

    # --- GET --------------------------------------------------------------------

    def do_GET(self):
        self._safely(self._get)

    def do_POST(self):
        self._safely(self._post)

    def _safely(self, handler):
        """An unexpected error answers 500 instead of dropping the
        connection; the traceback goes to the UI's terminal only."""
        try:
            handler()
        except Exception:
            import traceback
            traceback.print_exc()
            try:
                self.send_html(page("Error", "<p class='error'>Something went wrong in the web UI; "
                                    "the details are in its terminal.</p><p><a href='/'>Back</a></p>"),
                               HTTPStatus.INTERNAL_SERVER_ERROR)
            except OSError:
                pass

    def _get(self):
        url = urllib.parse.urlparse(self.path)
        path = url.path
        if path.startswith("/static/"):
            return self.static(path[len("/static/"):])
        if path == "/login":
            return self.send_html(page("Log in", LOGIN_FORM))
        token, session = self.session()
        if session is None:
            return self.redirect("/login")
        if account_view.blocked(session, path):
            return self.redirect(account_view.PATH)
        try:
            if path == account_view.PATH:
                return self.send_html(page("Change password", account_view.form(
                    csrf(session), session["must_change"]), session))
            if path == "/":
                return self.workspace(session, token)
            if path == "/batch":
                return self.home(session)
            if path == "/servers":
                return self.saved_servers(session)
            if path == "/servers/add":
                return self.add_page(session)
            if path.startswith("/servers/"):
                parts = path.split("/")
                if len(parts) == 4 and parts[3] == "apps":
                    return self.apps_page(session, parts[2], urllib.parse.parse_qs(url.query))
                if len(parts) == 3:
                    return self.server_page(session, parts[2])
            if path.startswith("/plans/"):
                return self.plan_page(session, path.split("/")[2])
            if path.startswith("/batches/"):
                return self.batch_page(session, path.split("/")[2])
            if path == "/jobs":
                return self.jobs_page(session)
            if path.startswith("/jobs/"):
                parts = path.split("/")
                if len(parts) == 4 and parts[3] == "poll":
                    return self.poll(session, parts[2], urllib.parse.parse_qs(url.query).get("offset", ["0"])[0])
                return self.job_page(session, parts[2])
        except KeyError as error:
            return self.fail(session, error.args[0] if error.args else error, status=HTTPStatus.NOT_FOUND)
        except (run.RunError, ApprovalError, ValueError, OSError) as error:
            return self.fail(session, error)
        self.send_html(page("Not found", "", session), HTTPStatus.NOT_FOUND)

    def static(self, name):
        files = {"style.css": "text/css; charset=utf-8", "app.js": "text/javascript; charset=utf-8"}
        if name not in files:
            return self.send_html("", HTTPStatus.NOT_FOUND)
        self._headers(HTTPStatus.OK, files[name])
        self.wfile.write((STATIC / name).read_bytes())

    def add_page(self, session, values=None, error=None, status=HTTPStatus.OK):
        """Add server; after a refused name (409) or an invalid one (400) the
        form comes back with its non-secret fields kept (UI spec 5.3)."""

        form = cleanup_view.render_add_form(csrf(session), values, error, lab_choice=self.app.config.testing)
        self.send_html(page("Add a server", form, session), status)

    def refused_add(self, session, refused):
        """The Add server form again, with the refusal (UI spec 5.3)."""
        self.add_page(session, refused.values, cleanup_view.render_segments(refused.segments), refused.status)

    def workspace(self, session, token=None):
        # The flash comes first in <main>, right after the heading (UI spec 9.1).
        body = cleanup_view.render_flash(self.app.sessions.pop_flash(token))
        body += ('<p class="hint">Resume with a saved server or connect a new one.</p>'
                '<div class="options">'
                '<a class="card option" href="/servers"><strong>Saved servers</strong>'
                '<span class="hint">Choose from your inventory and open its applications.</span></a>'
                '<a class="card option" href="/servers/add"><strong>Add server</strong>'
                '<span class="hint">Check a new server\'s host key, then save it or use it for this '
                'setup only.</span></a>'
                '</div>')
        temps = self.app.temporary_of(session["user"])
        if temps:
            rows = "".join(
                f'<tr><td>{esc(m["target_id"])}</td><td><code>{esc(m["host"])}</code></td>'
                f'<td>{esc(time.strftime("%H:%M UTC", time.gmtime(m["expires"])))}</td>'
                f'<td><a href="/servers/{esc(m["target_id"])}/apps">Applications &rarr;</a></td>'
                f'<td><form method="post" action="/servers/{esc(m["target_id"])}/end" class="inline">'
                f'{csrf(session)}<input type="hidden" name="connection" value="{esc(m["tag"])}">'
                f'<button>End access</button></form></td></tr>' for m in temps)
            body += ('<h2>This setup only</h2><p class="hint">Servers you connected without saving. '
                     'Only you see them.</p><table><tr><th scope="col">Server</th><th scope="col">Host</th>'
                     f'<th scope="col">Access ends</th><th scope="col">Open</th><th scope="col"></th></tr>{rows}</table>')
        body += cleanup_view.render_pending(self.app.pending_cleanup_of(session["user"]), csrf(session))
        self.send_html(page("Workspace", body, session))

    def saved_servers(self, session):
        targets = self.app.targets()
        if not targets:
            body = ('<p>No saved servers yet.</p>'
                    '<p><a class="button" href="/servers/add">Add server</a></p>')
            return self.send_html(page("Saved servers", body, session))
        rows = "".join(
            f'<tr><td><a href="/servers/{esc(t["target_id"])}">{esc(t["target_id"])}</a></td>'
            f'<td><code>{esc(t["host"])}</code></td>'
            + (f'<td>{"lab" if self.app.lab(t) else ""}</td>' if self.app.config.testing else "")
            + f'<td><a href="/servers/{esc(t["target_id"])}/apps" '
            f'aria-label="Applications on {esc(t["target_id"])}">Applications &rarr;</a></td></tr>'
            for t in targets)
        body = ('<p class="hint">Choose a server to browse its applications.</p>'
                '<table><caption class="visually-hidden">Saved servers</caption>'
                '<tr><th scope="col">Server</th><th scope="col">Host</th>'
                + ('<th scope="col">Kind</th>' if self.app.config.testing else '')  # release: no lab kind
                + f'<th scope="col">Open</th></tr>{rows}</table>'
                '<p class="hint"><a href="/batch">Batch plan</a> (several servers or applications) '
                'stays available from the earlier screen.</p>')
        self.send_html(page("Saved servers", body, session))

    def apps_page(self, session, target, query):
        entry = self.app.target_entry(target, session["user"])
        search = (query.get("q") or [""])[-1].strip()[:64]
        category = (query.get("category") or [""])[-1]
        chosen = (query.get("app") or [""])[-1]
        catalog = self.app.catalog()
        by_id = {a["id"]: a for a in catalog}
        # The selection lives in the URL (sel=…), so it survives choosing a
        # row or filtering, with or without JavaScript.
        selected = [c for c in dict.fromkeys(query.get("sel") or []) if c in by_id][:MAX_SELECTED]
        if category not in CATEGORY_LABELS:
            category = ""
        record, unavailable = self.app.installed(target)
        recorded = (record or {}).get("components", {})
        managed = managed_by(catalog, recorded)
        needle = search.lower()
        shown = [a for a in catalog
                 if (not category or a["category"] == category)
                 and (not needle or needle in search_text(a))]

        def link(app_id):
            params = [("app", app_id)]
            if search:
                params.append(("q", search))
            if category:
                params.append(("category", category))
            params += [("sel", c) for c in selected]
            return f"/servers/{target}/apps?" + urllib.parse.urlencode(params)

        def tags(app):
            out = ""
            if app["id"] in recorded:
                how = recorded[app["id"]].get("how")
                out += ('<span class="chip ok">Installed (adopted)</span>' if how == "adopted"
                        else '<span class="chip ok">Installed</span>')
            if app["id"] in managed:
                out += f'<span class="chip warn">Managed by {esc(managed[app["id"]])}</span>'
            if app["draft"]:
                out += '<span class="chip warn">Draft</span>'
            return out

        def state_attrs(app):
            installed = "" if record is None else ("1" if app["id"] in recorded else "0")
            return (f'data-id="{esc(app["id"])}" data-name="{esc(app["name"])}" '
                    f'data-installed="{installed}" data-draft="{"1" if app["draft"] else "0"}"')

        CURRENT = ' aria-current="true"'
        rows = "".join(
            f'<li><input type="checkbox" class="pick" form="plan-form" name="component" value="{esc(a["id"])}" '
            f'{state_attrs(a)} aria-label="Select {esc(a["name"])}"{" checked" if a["id"] in selected else ""}>'
            f'<a class="app-row" href="{esc(link(a["id"]))}" data-search="{esc(search_text(a))}" '
            f'data-category="{esc(a["category"])}"{CURRENT if a["id"] == chosen else ""}>'
            f'<span><strong>{esc(a["name"])}</strong> <span class="hint">· {esc(a["label"])}</span>'
            f'{"<span class=\"desc\">" + esc(a["description"]) + "</span>" if a["description"] else ""}</span>'
            f'<span class="tags">{tags(a)}</span></a></li>'
            for a in shown)
        options = "".join(f'<option value="{esc(k)}"{" selected" if k == category else ""}>{esc(v)}</option>'
                          for k, v in sorted(CATEGORY_LABELS.items(), key=lambda kv: kv[1]))
        state = ('<p class="hint">Installed state: from DSSA\'s install record on the server. A control panel '
                 'installed without DSSA is found when you plan.</p>' if record is not None
                 else f'<p class="warn" role="status">Installed state unavailable: {esc(unavailable.rstrip("."))}. '
                      'Every action is offered; the planner checks the server.</p>')
        filters = (f'<form method="get" action="/servers/{esc(target)}/apps" class="filters" role="search" id="filters">'
                   f'<label>Search <input type="search" name="q" value="{esc(search)}" id="app-search" '
                   f'autocomplete="off"></label>'
                   f'<label>Category <select name="category" id="app-category"><option value="">All categories</option>'
                   f'{options}</select></label>'
                   + (f'<input type="hidden" name="app" value="{esc(chosen)}">' if chosen else "")
                   + "".join(f'<input type="hidden" name="sel" value="{esc(c)}" class="keep-sel">' for c in selected)
                   + '<button>Filter</button></form>')
        listing = (f'<ul class="catalog" id="app-list" aria-label="Applications">{rows}</ul>' if rows
                   else '<p class="hint" id="app-empty">No matching applications.</p>')
        # Selected applications the filter hides still belong to the plan.
        shown_ids = {a["id"] for a in shown}
        kept = "".join(f'<input type="hidden" class="pick" name="component" value="{esc(c)}" {state_attrs(by_id[c])}>'
                       for c in selected if c not in shown_ids)
        temp = entry.get("temporary")
        where = (f' · This setup only, access ends {esc(time.strftime("%H:%M UTC", time.gmtime(temp["expires"])))}'
                 if temp else " · Saved server")
        side = (self.details(by_id.get(chosen), selected, managed)
                + self.selection(session, entry, by_id, recorded, record is not None, selected, kept, target))
        body = (f'<p><a href="{"/" if temp else "/servers"}">&larr; {"Workspace" if temp else "Saved servers"}</a></p>'
                f'<p>{esc(target)} · <code>{esc(entry["host"])}</code>{" · lab" if self.app.lab(entry) else ""}{where}</p>'
                f'{state}<div class="grid"><section class="card">{filters}{listing}</section>'
                f'<section class="card" aria-live="polite">{side}</section></div>')
        self.send_html(page("Applications", body, session))

    @staticmethod
    def details(app, selected, managed):
        """The chosen row's description (its link), next to the selection."""

        if app is None:
            return ""
        notes = ""
        if app["id"] in managed:
            notes = (f'<p class="notice">Managed by {esc(managed[app["id"]])}: use the panel\'s own tools. '
                     'The planner holds this for review on a panel server.</p>')
        if app["draft"]:
            notes += '<p class="warn">Draft component: lab servers only.</p>'
        where = ("In your selection." if app["id"] in selected
                 else "Tick its box in the list to add it to your selection.")
        return (f'<h2 id="selected-app" tabindex="-1">{esc(app["name"])}</h2>'
                f'<p class="hint">{esc(app["label"])} · <code>{esc(app["id"])}</code></p>'
                f'{"<p>" + esc(app["description"]) + "</p>" if app["description"] else ""}{notes}'
                f'<p class="hint" id="chosen-hint" data-id="{esc(app["id"])}">{where}</p><hr>')

    def selection(self, session, entry, by_id, recorded, known, selected, kept, target):
        """One action for every selected application, then one plan."""

        names = "".join(f'<li>{esc(by_id[c]["name"])}</li>' for c in selected)
        installed = {c in recorded for c in selected} if known else set()
        mixed = len(installed) > 1
        if installed == {True}:
            default = "update"
        else:
            default = "install"
        hints = {"install": "not installed", "adopt": "installed without DSSA",
                 "update": "installed", "remove": "installed by DSSA"}
        needs = {"install": "0", "adopt": "0", "update": "1", "remove": "1"}
        radios = "".join(
            f'<label><input type="radio" name="operation" value="{op}" data-needs="{needs[op]}" required'
            f'{" checked" if op == default else ""}> {esc(OPERATION_LABELS[op])} '
            f'<span class="hint">({hints[op]})</span></label>'
            for op in ("install", "adopt", "update", "remove"))
        drafts = any(by_id[c]["draft"] for c in selected)
        draft = '<div id="draft-choice" hidden></div>' if not self.app.config.testing else (
            f'<div id="draft-choice"{"" if drafts else " hidden"}>' + (
            '<label><input type="checkbox" name="allow_draft" value="1"> allow the drafts in this selection '
            '(you type each draft\'s name again at approval)</label>' if self.app.lab(entry) else
            '<p class="hint">Drafts run on lab servers only; on this server the planner holds them.</p>')
            + '</div>')
        return (f'<form method="post" action="/servers/{esc(target)}/plan" id="plan-form">{csrf(session)}'
                f'<h2>Selected (<span id="sel-count" tabindex="-1">{len(selected)}</span>)</h2>'
                f'<ul id="sel-list">{names}</ul>{kept}'
                f'<p class="hint" id="sel-empty"{" hidden" if selected else ""}>Tick one or more applications '
                f'in the list. They go into one plan, with one approval.</p>'
                f'<p><a href="/servers/{esc(target)}/apps" id="sel-clear"{"" if selected else " hidden"}>'
                f'Clear selection</a></p>'
                f'<fieldset><legend>Action for all selected</legend>{radios}</fieldset>'
                f'<p class="warn" id="sel-mixed"{"" if mixed else " hidden"}>Your selection mixes installed and '
                f'not installed applications. One plan has one action: split them into two plans.</p>'
                f'{draft}<button id="plan-button">Review plan</button>'
                f'<p class="hint">Planning reads the server and changes nothing. Approval and Apply '
                f'are separate steps.</p></form>')

    def home(self, session):
        """The earlier multi-server, multi-component form (batches, decision 7), now at /batch."""
        rows = "".join(
            f'<tr><td><a href="/servers/{esc(t["target_id"])}">{esc(t["target_id"])}</a></td>'
            f'<td>{esc(t["host"])}</td>'
            + (f'<td>{"lab" if self.app.lab(t) else ""}</td>' if self.app.config.testing else "")
            + f'<td><input type="checkbox" name="targets" value="{esc(t["target_id"])}"></td></tr>'
            for t in self.app.targets())
        catalog = load_component_definitions(self.app.config.definitions_dir)
        offered = {a["id"] for a in self.app.catalog()}
        catalog = {c: d for c, d in catalog.items() if c in offered}
        options = "".join(f'<label><input type="checkbox" name="components" value="{esc(c)}"> '
                          f'{esc(c)} <small>{esc(catalog[c].display_name)}</small></label>' for c in sorted(catalog))
        body = (f'<form method="post" action="/plan">{csrf(session)}'
                f'<table><tr><th>Server</th><th>Host</th>{"<th></th>" if self.app.config.testing else ""}'
                f'<th>Plan</th></tr>{rows}</table>'
                f'<fieldset><legend>Components</legend>{options}</fieldset>'
                f'<label>Operation <select name="operation">'
                + "".join(f'<option value="{o}">{o}</option>' for o in OPERATIONS)
                + '</select></label> <label><input type="checkbox" name="all_or_nothing" value="1"> all or nothing</label> '
                + ('<label><input type="checkbox" name="allow_draft" value="1"> allow drafts (lab servers only)</label> '
                   if self.app.config.testing else '')
                + '<button>Make plan</button><p class="hint">Several servers make a batch: one approval, '
                'applied server by server, stopping at the first failure.</p></form>')
        self.send_html(page("Batch plan", body, session))

    # Not "server": BaseHTTPRequestHandler.server is the HTTP server itself.
    def server_page(self, session, target):
        if not TARGET_RE.fullmatch(target):
            raise ValueError("Invalid server.")
        if target in self.app.temporary:
            self.app.target_entry(target, session["user"])  # the owner only
            record = run.read_record(target, self.app.inventory(target), **self.app.access(target))
        else:
            record = run.read_record(target, self.app.inventory())
        rows = "".join(
            f'<tr><td>{esc(c)}</td><td>{esc(e.get("how"))}</td><td>{esc(e.get("recorded_at"))}</td>'
            f'<td>{esc(", ".join(p["package"] + " " + p["version"] for p in e.get("packages", [])))}</td></tr>'
            for c, e in sorted(record["components"].items()))
        body = (f'<p><a href="/servers/{esc(target)}/apps">Applications on {esc(target)} &rarr;</a></p>'
                f'<h2>Installed by DSSA</h2><table><tr><th>Component</th><th>How</th><th>When</th>'
                f'<th>Packages</th></tr>{rows or "<tr><td colspan=4>Nothing recorded yet.</td></tr>"}</table>')
        self.send_html(page(target, body, session))

    def plan_page(self, session, plan_id):
        # Decided once in plan_view (shared with the JSON API).
        view, plan = plan_view.plan_state(self.app, session["user"], plan_id)
        if view["historical"]:
            return self.historical_plan_page(session, plan_id, plan)
        body = plan_summary(plan, not self.app.config.testing) + plan_view.render_controls(view, csrf(session))
        if view["already_run"]:
            # The saved report with the panel login; the password link only
            # for its recorded owner, who can also make a new one.
            share = self.app.shares.for_owner(plan_id, session["user"])
            target = plan["target"]["target_id"]
            host = self.app.connection_host(plan_id)
            if host is None and target not in self.app.temporary:
                try:
                    host = self.app.host_of(target)
                except run.RunError:
                    host = None
            body += saved_run_report(plan_id, plan, host, share, self.recovery(session, plan_id, plan, share))
        self.send_html(page("Plan", body, session))

    def recovery(self, session, plan_id, plan, share):
        """The owner's choice of connection for a new password link (only
        with the owner's own record; nothing is computed for anyone else)."""
        if share is None:
            return None
        return {"csrf": csrf(session), "plan_id": plan_id,
                "connections": self.app.share_connections(session["user"], plan)}

    def historical_plan_page(self, session, plan_id, plan):
        """Read-only: the plan as stored and its saved result, without SSH,
        preflight or any action (Codex review of 839a377)."""

        target = plan["target"]["target_id"]
        legacy = (self.app.plan_owners.get(plan_id) or {}).get("connection") is None
        # Authorized by plan_page (recorded owner) before this reads anything.
        # Offline: the owner's private Secret Share record, if one exists.
        share = self.app.shares.for_owner(plan_id, session["user"])
        body = plan_summary(plan, not self.app.config.testing) + saved_run_report(
            plan_id, plan, self.app.connection_host(plan_id), share, self.recovery(session, plan_id, plan, share))
        body += (f'<p class="notice" role="status">This plan was made on an earlier temporary connection to '
                 f'<b>{esc(target)}</b>{" before ownership was recorded" if legacy else ", which has ended"}. '
                 f'You can read it and its saved run report here, but it cannot be approved, applied, '
                 f'reported on the server again or resumed. '
                 f'To work on the server, connect again and make a new plan.</p>')
        self.send_html(page("Plan", body, session))

    def batch_page(self, session, batch_id):
        from bridge.webui import batch_view
        batch_view.get_view(self.app, session["user"], batch_id)
        batch = self.app.batches[batch_id]
        parts, plans = [], []
        for plan_id in batch["plans"]:
            plan_bytes, plan, _ = run.load_plan(plan_id)
            plans.append(plan)
            parts.append(plan_table(plan, not self.app.config.testing) + f'<p>Plan hash <code>{esc(plan_digest(plan_bytes))}</code></p>')
        body = f'<p>State: <b>{esc(batch["state"])}</b></p>' + "".join(parts)
        if any(self.app.release_refuses(plan) for plan in plans):
            body += f'<p class="error" role="alert">{esc(TESTING_PLAN_REFUSED)}</p>'
        elif batch["state"] == "planned":
            fields, seen = [], set()
            for plan in plans:
                for name, what, warnings in risky_steps(plan, include_drafts=True):
                    if name not in seen:
                        seen.add(name)
                        notes = "".join(f'<p class="warn">{esc(w)}</p>' for w in warnings)
                        fields.append(f'{notes}<label>Type <b>{esc(name)}</b> to {esc(what)} on every server: '
                                      f'<input name="name_{esc(name)}" autocomplete="off" required></label>')
            body += (f'<form method="post" action="/batches/{batch_id}/approve">{csrf(session)}'
                     f'<p>One approval for all {len(plans)} plans above (each bound to its hash).</p>'
                     f'{"".join(fields)}{REVIEWED_BOX}'
                     f'<button>Approve batch</button></form>')
        elif batch["state"] == "approved":
            body += (f'<form method="post" action="/batches/{batch_id}/apply">{csrf(session)}'
                     f'<button>Apply server by server</button></form>')
        body += "".join(f'<p><a href="/jobs/{j}">Run {esc(j)}</a></p>' for j in batch["jobs"])
        self.send_html(page("Batch", body, session))

    def jobs_page(self, session):
        rows = "".join(
            f'<tr><td><a href="/jobs/{j.id}">{esc(j.id)}</a></td><td>{esc(j.kind)}</td><td>{esc(j.target)}</td>'
            f'<td>{esc(j.user)}</td><td>{"running" if j.finished is None else esc(j.code)}</td></tr>'
            for j in self.app.jobs.recent() if self.app.may_see_job(session["user"], j))
        self.send_html(page("Runs", f'<table><tr><th>Run</th><th>Kind</th><th>Server</th><th>By</th>'
                                    f'<th>Exit</th></tr>{rows}</table>', session))

    def job_page(self, session, job_id):
        job = self.visible_job(session, job_id)
        if job is None:
            raise KeyError("No such run.")
        body = (f'<p>{esc(job.kind)} of plan <a href="/plans/{esc(job.plan_id)}">{esc(job.plan_id)}</a> '
                f'on {esc(job.target)}</p><pre id="terminal" data-job="{esc(job.id)}"></pre>'
                f'<form id="input" method="post" action="/jobs/{esc(job.id)}/input">{csrf(session)}'
                f'<label>Type into the server\'s terminal (for example the sudo password; it is not shown or stored): '
                f'<input type="password" name="line" autocomplete="off"></label><button>Send</button></form>'
                f'<p id="status"></p>')
        if job.user == session["user"] and getattr(job, "finished", None) is None:
            body += (f'<form method="post" action="/jobs/{esc(job.id)}/stop">{csrf(session)}'
                     '<p>Stop closes the SSH connection. A remote installer may continue; '
                     'check Report before retrying.</p><button>Stop run</button></form>')
        self.send_html(page("Run", body, session))

    def visible_job(self, session, job_id):
        job = self.app.jobs.get(job_id) if JOB_ID_RE.fullmatch(job_id) else None
        if job is None or not self.app.may_see_job(session["user"], job):
            return None
        return job

    def poll(self, session, job_id, offset):
        job = self.visible_job(session, job_id)
        if job is None or not offset.isdigit():
            return self.send_json({"error": "No such run."}, HTTPStatus.NOT_FOUND)
        self.send_json(job.view(int(offset)))

    # --- POST -------------------------------------------------------------------

    def _post(self):
        path = urllib.parse.urlparse(self.path).path
        try:
            form = self.form()
        except (ValueError, UnicodeDecodeError) as error:
            return self.send_html(page("Not done", esc(error)), HTTPStatus.BAD_REQUEST)
        if path == "/login":
            return self.login(form)
        token, session = self.session()
        if session is None:
            return self.redirect("/login")
        if not Sessions.csrf_ok(session, form.get("csrf")):
            return self.send_html(page("Refused", "<p>The form expired; reload the page.</p>", session),
                                  HTTPStatus.FORBIDDEN)
        user = session["user"]
        if account_view.blocked(session, path):
            return self.redirect(account_view.PATH)
        if path == account_view.PATH:
            return self.change_password(token, session, form)
        try:
            if path == "/logout":
                self.app.sessions.logout(token)
                self.app.audit(user, "logout")
                if user not in self.app.sessions.active_users():
                    for meta in self.app.temporary_of(user):
                        threading.Thread(target=self.app.end_temporary,
                                         args=(user, meta["target_id"], "signed out", meta["tag"]),
                                         daemon=True).start()
                return self.redirect("/login", [("Set-Cookie", self.cookie("", expire=True))])
            if path == "/plan":
                return self.post_plan(user, form)
            parts = path.split("/")
            if len(parts) == 4 and parts[1] == "servers" and parts[3] == "plan":
                return self.post_single_plan(user, parts[2], form)
            if len(parts) == 4 and parts[1] == "servers" and parts[3] == "end":
                # Ends the connection its form was rendered for (round 6), for its
                # owner only, and reports the settled outcome once (UI spec 7.1).
                servers_view.end_access(self.app, token, user, parts[2], form.get("connection", ""))
                return self.redirect("/")
            if len(parts) == 5 and parts[1] == "servers" and parts[3:] == ["cleanup", "retry"]:
                servers_view.retry_cleanup(self.app, token, user, parts[2], form.get("connection", ""))
                return self.redirect("/")
            if path == "/servers/scan":
                return self.post_scan(session, form)
            if path == "/servers/enrol":
                return self.post_enrol(session, form)
            parts = path.split("/")
            if len(parts) == 4 and parts[1] == "plans" and PLAN_ID_RE.fullmatch(parts[2]):
                plan_id, action = parts[2], parts[3]
                if action == "approve":
                    self.app.approve(user, plan_id, self.typed(form))
                    return self.redirect(f"/plans/{plan_id}")
                if action == "apply":
                    return self.redirect(f"/jobs/{self.app.start_apply(user, plan_id).id}")
                if action in ("report", "resume"):
                    return self.redirect(f"/jobs/{self.app.start_remote(user, action, plan_id).id}")
                if action == "share":
                    job = self.app.start_reshare(user, plan_id, form.get("connection", ""))
                    return self.redirect(f"/jobs/{job.id}")
            if len(parts) == 4 and parts[1] == "batches" and parts[2] in self.app.batches:
                if parts[3] == "approve":
                    from bridge.webui import batch_view
                    batch_view.approve(self.app, user, parts[2], self.typed(form), form.get("reviewed") == "1")
                elif parts[3] == "apply":
                    from bridge.webui import batch_view
                    batch_view.apply(self.app, user, parts[2])
                return self.redirect(f"/batches/{parts[2]}")
            if len(parts) == 4 and parts[1] == "jobs" and parts[3] == "stop":
                job = self.visible_job(session, parts[2])
                if job is None:
                    raise KeyError("No such run.")
                if job.user != user:
                    raise ApprovalError("Only the user who started this run can stop it.")
                job.stop()
                self.app.audit(user, "job_stop_requested", job=job.id, plan_id=job.plan_id, target=job.target)
                return self.redirect(f"/jobs/{job.id}")
            if len(parts) == 4 and parts[1] == "jobs" and parts[3] == "input":
                job = self.visible_job(session, parts[2])
                if job is None:
                    raise KeyError("No such run.")
                # Only the user who started the run types into it: its prompts
                # are sudo and confirmations (lab finding, items 2–3).
                if job.user != user:
                    raise ApprovalError(f"Only {job.user}, who started this run, can type into it.")
                job.send(form.get("line", ""))
                return self.send_json({"sent": True})
        except (run.RunError, ApprovalError, enrolment.EnrolError, ValueError, KeyError, OSError) as error:
            back = "/"
            if path.startswith("/servers/") and path.endswith("/plan") and TARGET_RE.fullmatch(path.split("/")[2]):
                back = f"/servers/{path.split('/')[2]}/apps"
            if isinstance(error, KeyError) and error.args:
                error = error.args[0]
            return self.fail(session, error, back)
        self.send_html(page("Not found", "", session), HTTPStatus.NOT_FOUND)

    def typed(self, form):
        typed = {k[len("name_"):]: v for k, v in form.items() if k.startswith("name_")}
        # Decision 3a (2026-11-25): in the web UI the ticked review box is the
        # confirmation; typed names stay for risky actions. approve_plan gets the
        # same confirmation as the command line, so every check is unchanged.
        typed["_confirm"] = CONFIRMATION if form.get("reviewed") == "1" else ""
        return typed

    def cookie(self, value, expire=False):
        parts = [f"{COOKIE}={value}", "Path=/", "HttpOnly", "SameSite=Strict"]
        if self.secure:
            parts.append("Secure")
        if expire:
            parts.append("Max-Age=0")
        return "; ".join(parts)

    def login(self, form):
        try:
            token = self.app.sessions.login(form.get("user", ""), form.get("password", ""))
        except AuthError as error:
            self.app.audit(form.get("user", "")[:32], "login_failed")
            return self.send_html(page("Log in", f'<p class="error">{esc(error)}</p>{LOGIN_FORM}'),
                                  HTTPStatus.UNAUTHORIZED)
        self.app.audit(form.get("user"), "login")
        self.redirect("/", [("Set-Cookie", self.cookie(token))])

    def change_password(self, token, session, form):
        """The user's own password: every other session ends (owner decision
        2026-12-01); this browser gets a new session."""

        try:
            if form.get("new", "") != form.get("again", ""):
                raise AuthError("The new passwords differ.")
            new_token = self.app.sessions.change_password(token, form.get("current", ""), form.get("new", ""))
        except AuthError as error:
            self.app.audit(session["user"], "password_change_failed")
            return self.send_html(page("Change password", account_view.form(
                csrf(session), session["must_change"], str(error)), session), HTTPStatus.BAD_REQUEST)
        self.app.audit(session["user"], "password_changed")
        self.app.drop_pending_of(session["user"])
        self.redirect("/", [("Set-Cookie", self.cookie(new_token))])

    def post_plan(self, user, form):
        targets = self.fields.get("targets", [])
        components = self.fields.get("components", [])
        plan_ids = self.app.make_plans(user, targets, components, form.get("operation", "install"),
                                       form.get("all_or_nothing") == "1", form.get("allow_draft") == "1")
        if len(plan_ids) == 1:
            return self.redirect(f"/plans/{plan_ids[0]}")
        return self.redirect(f"/batches/{self.app.new_batch(user, plan_ids)}")

    def post_single_plan(self, user, target, form):
        # One or more applications (decision A) and exactly one action; a
        # repeated action is refused, not reduced to its last value.
        if len(self.fields.get("operation", [])) != 1:
            raise ValueError("Choose exactly one action.")
        components = list(dict.fromkeys(self.fields.get("component", [])))
        plan_id = self.app.make_app_plan(user, target, components, form["operation"],
                                         form.get("allow_draft") == "1")
        return self.redirect(f"/plans/{plan_id}")

    def post_scan(self, session, form):
        values = servers_view.form_values(form.get, self.app.config.testing)
        try:
            shown = servers_view.scan(self.app, session["user"], values)
        except servers_view.Refused as refused:
            return self.refused_add(session, refused)
        self.send_html(page(f"Add {shown['name']}", servers_view.render_scan(shown, csrf(session)), session))

    def post_enrol(self, session, form):
        try:
            result = servers_view.enrol(self.app, session["user"], form.get("pending", ""),
                                        form.get("password", ""), form.get("fingerprint", ""))
        except servers_view.Refused as refused:
            return self.refused_add(session, refused)
        target = result["target_id"]
        self.redirect(f"/servers/{target}/apps" if result["temporary"] else f"/servers/{target}")


LOGIN_FORM = ('<form method="post" action="/login"><label>User <input name="user" autocomplete="username" required></label>'
              '<label>Password <input type="password" name="password" autocomplete="current-password" required></label>'
              '<button>Log in</button></form>')


def serve(app, host, port, certfile=None, keyfile=None, api_socket=None, api_group=None):
    """Serve until interrupted. HTTPS unless bound to 127.0.0.1 without a certificate.
    api_socket: also serve the JSON API for the Node.js frontend on this Unix
    socket, in this process (one App: shared sessions and runs)."""

    if not certfile and host != "127.0.0.1":
        raise SystemExit("Refusing plain HTTP on a non-loopback address; pass --cert and --key.")
    if api_socket:
        from bridge.webui.api import serve_api
        serve_api(app, api_socket, api_group)
    handler = type("BoundHandler", (Handler,), {"app": app, "secure": bool(certfile)})

    def sweep():
        # Item 2: sessions live in memory, so after a restart every temporary
        # server's owner is signed out and its access ends now.
        while True:
            try:
                app.sweep_temporary(app.sessions.active_users())
            except Exception:  # keep sweeping; details go to the terminal
                import traceback
                traceback.print_exc()
            time.sleep(60)

    threading.Thread(target=sweep, daemon=True, name="dssa-temp-sweeper").start()
    httpd = ThreadingHTTPServer((host, port), handler)
    if certfile:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(certfile, keyfile)
        httpd.socket = context.wrap_socket(httpd.socket, server_side=True)
    mode = "testing (lab servers and drafts)" if app.config.testing else "release"
    api = f", API on {api_socket}" if api_socket else ""
    print(f"DSSA web UI {VERSION}, {mode}, on {'https' if certfile else 'http'}://{host}:{port}/{api}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


def serve_api_only(app, api_socket, api_group=None):
    """Production Node bridge: Unix API only, no Python HTTP listener."""
    if not api_socket:
        raise ValueError("API-only mode requires --api-socket.")
    from bridge.webui.api import open_socket
    server = open_socket(app, api_socket, api_group)
    stopped = threading.Event()

    def sweep():
        while not stopped.is_set():
            try:
                app.sweep_temporary(app.sessions.active_users())
            except Exception:
                import traceback
                traceback.print_exc()
            stopped.wait(60)

    threading.Thread(target=sweep, daemon=True, name="dssa-temp-sweeper").start()
    print(f"DSSA bridge {VERSION}, {'testing' if app.config.testing else 'release'}, Unix API only", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stopped.set()
        server.server_close()
        app.shares.detach()
