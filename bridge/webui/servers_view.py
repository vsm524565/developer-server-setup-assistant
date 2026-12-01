"""Add server, host-key scan and enrolment, decided once (0.5.0 step 6).

The Python pages and the JSON API both call these, so the rules (name
checks before any network step, one generic refusal for other users'
names, the 10-minute host-key check, temporary versus saved enrolment)
live here only. Collision wording comes from pending_cleanup_view as
segments of plain text and links; each renderer escapes it.
"""

import secrets
import time

from bridge.webui import enrol as enrolment
from bridge.webui import pending_cleanup_view as cleanup_view

PENDING_TTL = 600  # seconds a confirmed host-key scan stays usable


class Refused(Exception):
    """The Add server form comes back (status 400 or 409) with its
    non-secret values kept and a message (segments)."""

    def __init__(self, status, values, segments):
        super().__init__("refused")
        self.status, self.values, self.segments = status, values, segments


def form_values(get, testing):
    """The Add server form's non-secret values. lab only in testing mode."""
    return {"name": get("name", "").strip(), "host": get("host", "").strip(), "port": get("port", ""),
            "user": get("user", "").strip(), "lab": testing and get("lab") == "1", "save": get("save") == "1"}


def check_name(app, user, values):
    """Refuse an invalid or taken name before any network step (UI spec 5)."""

    from bridge.webui.app import TARGET_RE

    name = values.get("name", "")
    if not TARGET_RE.fullmatch(name):
        raise Refused(400, values, [("text", cleanup_view.INVALID_NAME)])
    taken = app.check_name_availability(user, name)
    if taken is not None:
        raise Refused(409, values, cleanup_view.collision_segments(taken[0], name, taken[1]))


def scan(app, user, values):
    """Read the server's host keys and keep the check for PENDING_TTL.
    Returns what the confirmation page shows (no secrets)."""

    check_name(app, user, values)
    port = int(values.get("port") or 22)
    keys = enrolment.scan(values["host"], port)
    pending = secrets.token_hex(8)
    with app.lock:
        app.pending[pending] = {"host": values["host"], "port": port, "user": values["user"],
                                "name": values["name"], "lab": values["lab"], "keys": keys,
                                "save": values["save"], "by": user, "at": time.time()}
    return {"pending": pending, "host": values["host"], "port": port, "user": values["user"],
            "name": values["name"], "save": values["save"],
            "keys": [{"type": k["type"], "fingerprint": k["fingerprint"]} for k in keys]}


def enrol(app, user, pending_id, password, fingerprint):
    """Install the key for the confirmed host key. {"target_id", "temporary"};
    Refused when the name was taken meanwhile."""

    from bridge.webui.app import NameTaken

    with app.lock:
        pending = app.pending.pop(pending_id, None)
    if pending is None or pending["by"] != user or time.time() - pending["at"] > PENDING_TTL:
        raise ValueError("The host key check expired; start again.")
    try:
        if not pending.get("save"):
            meta = app.add_temporary(user, pending, password, fingerprint)
            return {"target_id": meta["target_id"], "temporary": True}
        entry = app.add_saved(user, pending, password, fingerprint)
        return {"target_id": entry["target_id"], "temporary": False}
    except NameTaken:
        # reserve_name stays the lock; the answer is the scan's (UI spec 5).
        values = {k: pending.get(k) for k in ("name", "host", "port", "user", "lab", "save")}
        check_name(app, user, values)
        raise Refused(409, values, cleanup_view.collision_segments("generic", values["name"])) from None


def render_scan(shown, csrf_field):
    """The host-key confirmation page's body (Python pages)."""
    esc = cleanup_view.esc
    use = ("used once to install the master's key, then dropped" if shown["save"] else
           "used once to install a key for this setup only, then dropped")
    choices = "".join(f'<label><input type="radio" name="fingerprint" value="{esc(k["fingerprint"])}" required> '
                      f'{esc(k["type"])} <code>{esc(k["fingerprint"])}</code></label>' for k in shown["keys"])
    return (f'<p>{esc(shown["host"])}:{shown["port"]} offers these host keys. Compare one with the server\'s own '
            f'(for example <code>ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub</code> on its console) '
            f'before you confirm it.</p><form method="post" action="/servers/enrol">{csrf_field}'
            f'<input type="hidden" name="pending" value="{shown["pending"]}">{choices}'
            f'<label>Password of <b>{esc(shown["user"])}</b> ({use}): '
            f'<input type="password" name="password" autocomplete="off" required></label>'
            f'<button>{"Confirm key and save server" if shown["save"] else "Confirm key and connect for this setup"}'
            f'</button></form>')


def end_access(app, token, user, target, connection):
    """End a temporary connection (its owner only); the result is the
    session's flash on the Workspace (UI spec 7.1)."""
    code, expires = app.end_temporary_result(user, target, "ended by the user", connection)
    app.sessions.set_flash(token, cleanup_view.flash("end", code, target, expires))


def retry_cleanup(app, token, user, target, connection):
    """One claim with the sweeper; one generic refusal (UI spec 6)."""
    code, expires = app.retry_cleanup(user, target, connection)
    shown = target if code != "refused" else ""
    app.sessions.set_flash(token, cleanup_view.flash("retry", code, shown, expires))
