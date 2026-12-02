"""The bridge's JSON API for the Node.js frontend (0.5.0, docs/design/nodejs-frontend.md).

Served on a Unix socket only (owner decision 2026-12-01): the socket is
0660 and owned by the web UI's account and a group the frontend's account
belongs to; nothing else can connect. It runs inside the same process as
the Python pages and shares their App: one set of sessions, runs and
temporary connections, so a screen not yet ported can still be served by
the Python pages with the same session.

Rules stay here, never in the frontend:
- Every call but login carries the session token (Authorization: Bearer).
- Every change also carries the session's CSRF token (X-DSSA-CSRF).
- Until a forced password change is done, only /api/me, the password change
  and logout answer; everything else is 403 password_change_required.
- An expired or missing session is 401 session_expired, never a redirect.
"""

import json
import os
import socketserver
import threading
import time
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
from pathlib import Path

from bridge.components import run
from bridge.components.approval import CONFIRMATION, ApprovalError
from bridge.webui import pending_cleanup_view as cleanup_view
from bridge.webui import enrol as enrolment
from bridge.webui import plan_view, report_view, batch_view
from bridge.webui import servers_view
from bridge.webui.app import (CATEGORY_LABELS, JOB_ID_RE, MAX_SELECTED, OPERATION_LABELS, PLAN_ID_RE, TARGET_RE,
                              managed_by)
from bridge.webui.auth import AuthError, Sessions
from bridge.webui.version import VERSION

MAX_BODY = 64 * 1024
ALLOWED_WHILE_FORCED = {("GET", "/api/me"), ("POST", "/api/account/password"), ("POST", "/api/logout")}


class ApiError(Exception):
    def __init__(self, status, code, message=""):
        super().__init__(message or code)
        self.status, self.code, self.message = status, code, message or code


class ApiHandler(BaseHTTPRequestHandler):
    app = None
    server_version = "DSSA-API"
    sys_version = ""

    def log_message(self, fmt, *args):  # no bodies, tokens or paths in logs
        pass

    def address_string(self):  # a Unix socket has no client address
        return "local"

    # --- plumbing ---------------------------------------------------------------

    def send(self, value, status=HTTPStatus.OK):
        data = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            raise ApiError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "too_large", "Request too large.")
        if not length:
            return {}
        try:
            value = json.loads(self.rfile.read(length))
        except ValueError:
            raise ApiError(HTTPStatus.BAD_REQUEST, "bad_json", "The request is not valid JSON.") from None
        if not isinstance(value, dict) or not all(isinstance(k, str) for k in value):
            raise ApiError(HTTPStatus.BAD_REQUEST, "bad_json", "The request must be a JSON object.")
        return value

    def token(self):
        auth = self.headers.get("Authorization", "")
        return auth[len("Bearer "):] if auth.startswith("Bearer ") else None

    def session(self, method, path):
        token = self.token()
        session = self.app.sessions.get(token)
        if session is None:
            raise ApiError(HTTPStatus.UNAUTHORIZED, "session_expired", "Sign in again.")
        if method == "POST" and not Sessions.csrf_ok(session, self.headers.get("X-DSSA-CSRF")):
            raise ApiError(HTTPStatus.FORBIDDEN, "csrf", "The form expired; reload the page.")
        if session.get("must_change") and (method, path) not in ALLOWED_WHILE_FORCED:
            raise ApiError(HTTPStatus.FORBIDDEN, "password_change_required", "Choose a new password first.")
        return token, session

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def _dispatch(self, method):
        path = self.path.split("?", 1)[0]
        try:
            body = self.body() if method == "POST" else {}
            self.send(self.route(method, path, body))
        except ApiError as error:
            self.send({"error": error.code, "message": error.message}, error.status)
        except AuthError as error:
            self.send({"error": "refused", "message": str(error)}, HTTPStatus.BAD_REQUEST)
        except servers_view.Refused as refused:
            # Add server comes back with its values and the message (UI spec 5.3).
            self.send({"error": "name_refused", "values": refused.values,
                       "segments": [list(s) for s in refused.segments]}, refused.status)
        except (run.RunError, enrolment.EnrolError, ValueError, OSError) as error:
            # As the Python pages' "Not done": the message, then the planner's issues.
            issues = [str(i) for i in getattr(error, "issues", []) if str(i) != str(error)]
            self.send({"error": "refused", "message": str(error), "issues": issues}, HTTPStatus.BAD_REQUEST)
        except KeyError as error:
            message = error.args[0] if error.args else "Not found."
            self.send({"error": "not_found", "message": str(message)}, HTTPStatus.NOT_FOUND)
        except Exception:  # noqa: BLE001 - details to the terminal only
            import traceback
            traceback.print_exc()
            self.send({"error": "internal", "message": "Something went wrong in the bridge."},
                      HTTPStatus.INTERNAL_SERVER_ERROR)

    # --- routes -------------------------------------------------------------------

    def route(self, method, path, body):
        app = self.app
        if (method, path) == ("POST", "/api/login"):
            return self.login(body)
        token, session = self.session(method, path)
        user = session["user"]
        if (method, path) == ("GET", "/api/me"):
            return self.me(session)
        if (method, path) == ("POST", "/api/logout"):
            return self.logout(token, user)
        if (method, path) == ("POST", "/api/account/password"):
            return self.change_password(token, session, body)
        if (method, path) == ("GET", "/api/servers"):
            return {"servers": [{"target_id": t["target_id"], "host": t["host"],
                                 **({"lab": app.lab(t)} if app.config.testing else {})}
                                for t in app.targets()]}
        if (method, path) == ("GET", "/api/jobs"):
            return {"jobs": [{"id": j.id, "kind": j.kind, "target": j.target, "user": j.user,
                              "plan_id": j.plan_id, "code": None if j.finished is None else j.code}
                             for j in app.jobs.recent() if app.may_see_job(user, j)]}
        if (method, path) == ("GET", "/api/workspace"):
            return self.workspace(token, user)
        if (method, path) == ("POST", "/api/servers/scan"):
            return self.scan(user, body)
        if (method, path) == ("POST", "/api/servers/enrol"):
            fields = self.texts(body, ("pending", "password", "fingerprint"))
            return servers_view.enrol(self.app, user, fields["pending"], fields["password"], fields["fingerprint"])
        if (method, path) == ("GET", "/api/batch"):
            return batch_view.get_form(app, user)
        if (method, path) == ("POST", "/api/plan"):
            return batch_view.create(app, user, body)
        parts = path.split("/")
        if len(parts) in (4, 5) and parts[1:3] == ["api", "batches"]:
            bid = parts[3]
            if method == "GET" and len(parts) == 4:
                return batch_view.get_view(app, user, bid)
            if method == "POST" and len(parts) == 5 and parts[4] == "approve":
                return batch_view.approve(app, user, bid, body.get("names", {}), body.get("reviewed") is True)
            if method == "POST" and len(parts) == 5 and parts[4] == "apply":
                return batch_view.apply(app, user, bid)
        if method == "GET" and len(parts) == 4 and parts[1:3] == ["api", "servers"]:
            return self.server_record(user, parts[3])
        if len(parts) == 5 and parts[1:3] == ["api", "servers"]:
            if (method, parts[4]) == ("GET", "apps"):
                return self.apps(user, parts[3])
            if (method, parts[4]) == ("POST", "plan"):
                return self.plan(user, parts[3], body)
            if (method, parts[4]) == ("POST", "remove"):
                confirm = body.get("confirm", "")
                if not isinstance(confirm, str):
                    raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "confirm must be text.")
                self.app.remove_saved(user, parts[3], confirm)
                return {}
            if (method, parts[4]) == ("POST", "end"):
                servers_view.end_access(self.app, token, user, parts[3], self.texts(body, ("connection",))["connection"])
                return {}
        if len(parts) == 6 and parts[1:3] == ["api", "servers"] and parts[4:] == ["cleanup", "retry"] and method == "POST":
            servers_view.retry_cleanup(self.app, token, user, parts[3], self.texts(body, ("connection",))["connection"])
            return {}
        if len(parts) in (4, 5) and parts[1:3] == ["api", "plans"]:
            return self.plan_call(method, user, parts[3], parts[4] if len(parts) == 5 else None, body)
        if len(parts) in (4, 5) and parts[1:3] == ["api", "jobs"]:
            return self.job_call(method, user, parts[3], parts[4] if len(parts) == 5 else None, body)
        raise ApiError(HTTPStatus.NOT_FOUND, "not_found", "No such API call.")

    def me(self, session):
        return {"user": session["user"], "must_change": bool(session.get("must_change")),
                "csrf": session["csrf"], "version": VERSION,
                "mode": "testing" if self.app.config.testing else "release"}

    def login(self, body):
        name, password = body.get("user"), body.get("password")
        if not isinstance(name, str) or not isinstance(password, str):
            raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "User and password are required.")
        try:
            token = self.app.sessions.login(name, password)
        except AuthError as error:
            self.app.audit(name[:32], "login_failed")
            raise ApiError(HTTPStatus.UNAUTHORIZED, "login_failed", str(error)) from None
        self.app.audit(name, "login")
        session = self.app.sessions.get(token)
        return {"token": token, **self.me(session)}

    def logout(self, token, user):
        """As the Python pages: the user's temporary servers end once their
        last session is gone."""
        self.app.sessions.logout(token)
        self.app.audit(user, "logout")
        if user not in self.app.sessions.active_users():
            for meta in self.app.temporary_of(user):
                threading.Thread(target=self.app.end_temporary,
                                 args=(user, meta["target_id"], "signed out", meta["tag"]), daemon=True).start()
        return {}

    def change_password(self, token, session, body):
        current, new, again = (body.get(k, "") for k in ("current", "new", "again"))
        if not all(isinstance(v, str) for v in (current, new, again)):
            raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "Passwords must be text.")
        try:
            if new != again:
                raise AuthError("The new passwords differ.")
            new_token = self.app.sessions.change_password(token, current, new)
        except AuthError as error:
            self.app.audit(session["user"], "password_change_failed")
            raise ApiError(HTTPStatus.BAD_REQUEST, "refused", str(error)) from None
        self.app.audit(session["user"], "password_changed")
        self.app.drop_pending_of(session["user"])
        return {"token": new_token, "flash": "password_changed", **self.me(self.app.sessions.get(new_token))}

    def workspace(self, token, user):
        """The flash (shown once), this user's temporary servers and their
        pending cleanups. Copy comes from pending_cleanup_view, as plain text."""
        hhmm = cleanup_view.hhmm
        return {"flash": cleanup_view.flash_view(self.app.sessions.pop_flash(token)),
                "temporary": [{"target_id": m["target_id"], "host": m["host"], "tag": m["tag"],
                               "expires": hhmm(m["expires"])} for m in self.app.temporary_of(user)],
                "pending": cleanup_view.pending_view(self.app.pending_cleanup_of(user))}

    @staticmethod
    def texts(body, names):
        """The named fields as text ("" when absent); anything else is refused."""
        values = {name: body.get(name, "") for name in names}
        if not all(isinstance(v, str) for v in values.values()):
            raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "Fields must be text.")
        return values

    def scan(self, user, body):
        """Add server, step 1: the name is checked before any network step;
        then the server's host keys are read for the user to compare."""
        fields = self.texts(body, ("name", "host", "port", "user"))
        flags = {k: body.get(k, False) for k in ("lab", "save")}
        if not all(isinstance(v, bool) for v in flags.values()):
            raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "lab and save must be true or false.")
        values = servers_view.form_values(
            lambda k, d=None: (("1" if flags[k] else "") if k in flags else fields.get(k, d)), self.app.config.testing)
        return servers_view.scan(self.app, user, values)

    def target(self, user, target):
        if not TARGET_RE.fullmatch(target):
            raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "Invalid server.")
        return self.app.target_entry(target, user)  # the owner only, else KeyError

    def apps(self, user, target):
        """Everything the Applications screen shows; the frontend filters and
        renders. Installed state comes from DSSA's install record (cached)."""
        entry = self.target(user, target)
        catalog = self.app.catalog()
        record, unavailable = self.app.installed(target)
        recorded = (record or {}).get("components", {})
        temp = entry.get("temporary")
        return {"target_id": target, "host": entry["host"], "lab": self.app.lab(entry),
                "temporary": {"expires": cleanup_view.hhmm(temp["expires"])} if temp else None,
                "testing": self.app.config.testing,
                "record_known": record is not None, "unavailable": unavailable,
                "recorded": {c: e.get("how") for c, e in recorded.items()},
                "managed": managed_by(catalog, recorded),
                "catalog": catalog, "categories": CATEGORY_LABELS,
                "operations": [{"id": op, "label": OPERATION_LABELS[op]}
                               for op in ("install", "adopt", "update", "remove")],
                "max_selected": MAX_SELECTED}

    def plan(self, user, target, body):
        """One server, one action, one or more applications: one plan. Same
        rules as the Python page: exactly one action, no repeats counted twice."""
        operations, components = body.get("operations"), body.get("components")
        if not isinstance(operations, list) or not isinstance(components, list) or \
                not all(isinstance(v, str) for v in operations + components):
            raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "operations and components must be lists of text.")
        if len(operations) != 1:
            raise ValueError("Choose exactly one action.")
        self.target(user, target)
        plan_id = self.app.make_app_plan(user, target, list(dict.fromkeys(components)), operations[0],
                                         body.get("allow_draft") is True)
        return {"plan_id": plan_id}

    def plan_call(self, method, user, plan_id, action, body):
        """The plan page's state; approve, apply, report and resume. Each
        refusal (ApprovalError, RunError) is a 400 with its message."""
        if (method, action) == ("GET", None):
            return report_view.get_view(self.app, user, plan_id)
        if method != "POST" or not PLAN_ID_RE.fullmatch(plan_id):
            raise ApiError(HTTPStatus.NOT_FOUND, "not_found", "No such API call.")
        if action == "approve":
            names = body.get("names", {})
            if not isinstance(names, dict) or not all(isinstance(v, str) for v in names.values()):
                raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "names must map names to text.")
            # Decision 3a: the ticked review box is the confirmation; typed
            # names stay for risky actions (as the Python pages).
            typed = {**names, "_confirm": CONFIRMATION if body.get("reviewed") is True else ""}
            self.app.approve(user, plan_id, typed)
            return {}
        if action == "apply":
            return {"job_id": self.app.start_apply(user, plan_id).id}
        if action in ("report", "resume"):
            return {"job_id": self.app.start_remote(user, action, plan_id).id}
        if action == "share":
            # The recorded owner's new password link through a chosen connection.
            connection = body.get("connection", "")
            if not isinstance(connection, str):
                raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "connection must be text.")
            return {"job_id": self.app.start_reshare(user, plan_id, connection).id}
        if action == "access":
            # The install owner's "Set up panel access" through a chosen connection.
            connection = body.get("connection", "")
            if not isinstance(connection, str):
                raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "connection must be text.")
            return {"job_id": self.app.start_access(user, plan_id, connection).id}
        raise ApiError(HTTPStatus.NOT_FOUND, "not_found", "No such API call.")

    def job_call(self, method, user, job_id, action, body):
        """A run its reader may see (as the Python pages' visible_job)."""
        job = self.app.jobs.get(job_id) if JOB_ID_RE.fullmatch(job_id) else None
        if job is None or not self.app.may_see_job(user, job):
            raise KeyError("No such run.")
        if (method, action) == ("GET", None):
            return {"id": job.id, "kind": job.kind, "plan_id": job.plan_id, "target": job.target, "user": job.user,
                    "can_stop": job.user == user and getattr(job, "finished", None) is None}
        if (method, action) == ("GET", "poll"):
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            offset = (query.get("offset") or ["0"])[0]
            if not offset.isdigit():
                raise KeyError("No such run.")
            return job.view(int(offset))
        if (method, action) == ("POST", "stop"):
            if job.user != user:
                raise ApprovalError("Only the user who started this run can stop it.")
            job.stop()
            self.app.audit(user, "job_stop_requested", job=job.id, plan_id=job.plan_id, target=job.target)
            return {"stop_requested": True}
        if (method, action) == ("POST", "input"):
            # Only the user who started the run types into it (sudo, confirmations).
            if job.user != user:
                raise ApprovalError(f"Only {job.user}, who started this run, can type into it.")
            line = body.get("line", "")
            if not isinstance(line, str):
                raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "line must be text.")
            job.send(line)
            return {"sent": True}
        raise ApiError(HTTPStatus.NOT_FOUND, "not_found", "No such API call.")

    def server_record(self, user, target):
        if not TARGET_RE.fullmatch(target):
            raise ApiError(HTTPStatus.BAD_REQUEST, "bad_request", "Invalid server.")
        if target in self.app.temporary:
            self.app.target_entry(target, user)  # the owner only, else KeyError
            record = run.read_record(target, self.app.inventory(target), **self.app.access(target))
        else:
            self.app.target_entry(target, user)
            record = run.read_record(target, self.app.inventory())
        return {"target_id": target, "components": [
            {"id": c, "how": e.get("how"), "recorded_at": e.get("recorded_at"),
             "packages": [{"package": p["package"], "version": p["version"]} for p in e.get("packages", [])]}
            for c, e in sorted(record["components"].items())]}


class UnixApiServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


def open_socket(app, path, group=None):
    """Bind the API socket (0660, optional group) and return the server."""

    path = Path(path)
    if path.is_symlink() or (path.exists() and not path.is_socket()):
        raise SystemExit(f"Refusing to replace {path}: not a socket.")
    if path.exists():
        path.unlink()
    handler = type("BoundApiHandler", (ApiHandler,), {"app": app})
    old = os.umask(0o117)
    try:
        server = UnixApiServer(str(path), handler)
    finally:
        os.umask(old)
    if group:
        import grp
        os.chown(path, -1, grp.getgrnam(group).gr_gid)
    os.chmod(path, 0o660)
    return server


def serve_api(app, path, group=None):
    """Serve the API on a background thread; returns the server."""

    server = open_socket(app, path, group)
    threading.Thread(target=server.serve_forever, daemon=True, name="dssa-api").start()
    return server
