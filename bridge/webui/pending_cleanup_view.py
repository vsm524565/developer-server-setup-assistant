"""Pending-cleanup views and copy for the web UI (docs/webui/pending-cleanup-ui-spec.md).

Server-rendered and usable without JavaScript: the Workspace section for a
user's own pending cleanups, the session flash banners for End access and
Retry cleanup, and the Add server form with its name-collision messages.
Every value shown is escaped here.
"""

import html
import time


def esc(value):
    return html.escape("" if value is None else str(value), quote=True)


def hhmm(expires):
    return time.strftime("%H:%M UTC", time.gmtime(expires)) if expires is not None else None


# --- flashes (section 7) ----------------------------------------------------------

OK, STATUS, ALERT, ERROR = ("notice ok", "status"), ("notice", "status"), ("notice", "alert"), ("notice error", "alert")

END_COPY = {
    "removed": (OK, "Temporary access to {t} was removed. The name {t} is now available again."),
    "expired": (OK, "Temporary key for {t} had already expired and local state was cleared. "
                    "The name {t} is now available again."),
    # Round 2: released, with the earlier folder still in place: no promise that enrolment works.
    "removed_leftover": (STATUS, "Temporary access to {t} was removed and the name {t} was released. "
                                "A folder from the earlier connection is still on the web UI host, so a new connection with this name may fail until that folder is cleared."),
    "expired_leftover": (STATUS, "Temporary key for {t} had already expired and the name {t} was released. "
                                "A folder from the earlier connection is still on the web UI host, so a new connection with this name may fail until that folder is cleared."),
    "done_audit_failed": (ALERT, "Access to {t} ended and the name was released, but the web UI audit log "
                                 "could not be written."),
    "pending_unknown": (STATUS, "Access to {t} is no longer active, but remote removal was not confirmed. "
                                "DSSA will retry every 60 seconds; the name stays reserved until cleanup and "
                                "local retirement finish."),
    "pending_retire": (STATUS, "Remote access to {t} is gone, but local retirement could not be recorded yet. "
                               "DSSA will retry every 60 seconds; the name stays reserved until local "
                               "retirement finishes."),
    "busy": (ERROR, "Access to {t} could not be ended yet because a run or another cleanup is in progress. "
                    "Try again once it finishes."),
    "refused_active": (ERROR, "Access to {t} could not be removed and remains active until {until}. "
                              "Try again shortly."),
    "stale": (STATUS, "That access to {t} has already ended, so nothing was removed."),
}

RETRY_COPY = {
    "removed": (OK, "Cleanup finished for {t}. Temporary access was removed and the name is now available "
                    "again."),
    "expired": (OK, "Cleanup finished for {t}: the temporary key had expired and local retirement completed. "
                    "The name is now available again."),
    "removed_leftover": (STATUS, "Cleanup finished for {t}: temporary access was removed and the name was "
                                "released. A folder from the earlier connection is still on the web UI host, so a new connection with this name may fail until that folder is cleared."),
    "expired_leftover": (STATUS, "Cleanup finished for {t}: the temporary key had expired and the name was "
                                "released. A folder from the earlier connection is still on the web UI host, so a new connection with this name may fail until that folder is cleared."),
    "done_audit_failed": (ALERT, "Cleanup finished for {t} and the name was released, but the web UI audit "
                                 "log could not be written."),
    "pending_unknown": (STATUS, "Cleanup for {t} is still pending (remote removal was not confirmed). DSSA "
                                "will retry every 60 seconds."),
    "pending_present": (STATUS, "The server reports that the temporary key for {t} is still installed, so "
                                "cleanup is still pending and the name stays reserved. DSSA will retry every 60 "
                                "seconds; the key stops working at {until}."),
    "pending_retire": (STATUS, "Remote access to {t} is gone, but local retirement is still pending. The name "
                               "remains reserved; DSSA will retry every 60 seconds."),
    "in_progress": (STATUS, "Cleanup for {t} is already running. Reload this page in a moment to check "
                            "whether it finished."),
    "needs_repair": (ERROR, "Cleanup for {t} cannot retry because its state or cleanup intent on the web UI "
                            "host is unreadable. Repair the record on the host first."),
    # One response for absent, foreign, unknown-owner and stale requests (6.2): no name in it.
    "refused": (STATUS, "That pending cleanup is no longer available for this connection."),
}


def flash(kind, code, target, expires=None):
    """The session flash for a result code (stored, then rendered once)."""
    return {"kind": kind, "code": code, "target": target, "until": hhmm(expires)}


def flash_view(value):
    """{css, role, text} for a stored flash, or None. text is plain (not
    HTML): the Python pages and the Node.js frontend escape it when they
    render it, so the wording lives here only."""
    if not value:
        return None
    table = END_COPY if value.get("kind") == "end" else RETRY_COPY
    (css, role), copy = table.get(value.get("code"), RETRY_COPY["refused"])
    text = copy.format(t="" if value.get("target") is None else str(value.get("target")),
                       until=value.get("until") or "its expiry time")
    return {"css": css, "role": role, "text": text}


def render_flash(value):
    view = flash_view(value)
    if view is None:
        return ""
    return f'<p class="{view["css"]}" role="{view["role"]}" id="flash">{esc(view["text"])}</p>'


# --- the Workspace section (section 4) ---------------------------------------------

STATES = {
    "removing": ("warn", "Removing…", "Cleanup is running now. Reload in a moment to check whether the name "
                                      "was released."),
    "pending": ("warn", "Cleanup pending", "Remote key removal was not confirmed. Key expires at {until}; name "
                                           "stays reserved until cleanup finishes and local retirement completes. "
                                           "Automatic retry runs every 60 seconds."),
    "retiring": ("warn", "Retiring locally", "Remote key is already gone. Waiting to finish local retirement so "
                                             "this name can be released."),
    "expired_retiring": ("warn", "Key expired · retiring", "Temporary key expired at {until} and no longer logs "
                                                          "in, but local retirement is still pending. Name stays "
                                                          "reserved until local retirement finishes."),
    "needs_repair": ("bad", "Needs host repair", "Cleanup state on the web UI host cannot be read, so automatic "
                                                 "retry is paused. Even after the key expires at {until}, this "
                                                 "name stays reserved until the record is repaired on the host."),
}
REPAIR_NO_EXPIRY = ("Cleanup state on the web UI host cannot be read, so automatic retry is paused. This name "
                    "stays reserved until the record is repaired on the host.")


def pending_view(entries, now=None):
    """The owner's pending cleanups as plain data (text is not HTML)."""

    now = time.time() if now is None else now
    out = []
    for entry in entries:
        until = hhmm(entry.get("expires"))
        tone, chip, copy = STATES[entry["state"]]
        if entry["state"] == "needs_repair" and entry.get("expires") is None:
            copy = REPAIR_NO_EXPIRY
        expiry = "—" if entry.get("expires") is None else (
            f"{until} (expired)" if now >= entry["expires"] else until)
        out.append({"target_id": entry["target_id"], "host": entry.get("host") or "—",
                    "tone": tone, "chip": chip, "text": copy.format(until="" if until is None else until),
                    "expiry": expiry, "tag": entry.get("tag"),
                    "retry": entry["state"] != "needs_repair", "disabled": entry["state"] == "removing"})
    return out


PENDING_INTRO = ("These temporary connections are no longer active. Remote keys stop working at their expiry "
                 "time, while each server name stays reserved until local retirement completes. Only you can "
                 "see your entries.")


def render_pending(entries, csrf_field, now=None):
    """The owner's "Pending access cleanup" section; empty when none."""

    if not entries:
        return ""
    rows = []
    for row in pending_view(entries, now):
        target = esc(row["target_id"])
        action = ""
        if row["retry"]:
            disabled = " disabled" if row["disabled"] else ""
            action = (f'<form method="post" action="/servers/{target}/cleanup/retry" class="inline">{csrf_field}'
                      f'<input type="hidden" name="connection" value="{esc(row["tag"])}">'
                      f'<button aria-label="Retry cleanup for {target}"{disabled}>Retry cleanup</button></form>')
        rows.append(f'<tr><td><strong>{target}</strong></td><td><code>{esc(row["host"])}</code></td>'
                    f'<td><span class="chip {row["tone"]}">{esc(row["chip"])}</span><span class="desc">'
                    f'{esc(row["text"])}</span></td><td>{esc(row["expiry"])}</td><td>{action}</td></tr>')
    return ('<section aria-labelledby="pending-cleanup-heading" class="card">'
            '<h2 id="pending-cleanup-heading">Pending access cleanup</h2>'
            f'<p class="hint">{PENDING_INTRO}</p><table><caption class="visually-hidden">Temporary server names awaiting access '
            'cleanup</caption><thead><tr><th scope="col">Server</th><th scope="col">Host</th>'
            '<th scope="col">Status</th><th scope="col">Key expiry</th><th scope="col">Action</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></section>')


# --- Add server and its collisions (section 5) -------------------------------------

def collision_segments(kind, name, expires=None):
    """The one generic message for every non-owner collision, or the owner's
    own guidance, as [("text", plain) | ("link", href, label)]. name is the
    value the user typed; renderers escape every text."""

    n = "" if name is None else str(name)
    if kind == "owner_pending":
        when = f" (key expiry: {hhmm(expires)})" if expires is not None else ""
        return [("text", f"{n} is still reserved while DSSA finishes cleaning up your earlier temporary "
                         f"connection{when}. "),
                ("link", "/#pending-cleanup-heading", "Check or retry cleanup on your Workspace"),
                ("text", ", or choose a different server name below.")]
    if kind == "owner_repair":
        return [("text", f"{n} is still reserved because DSSA cannot read its cleanup record on the web UI host. "
                         f"Automatic retry is paused until the record is repaired on the host; choose a different "
                         f"server name below.")]
    if kind == "owner_active":
        return [("text", f"You already have an active temporary connection named {n}. Open it from your "
                         f"Workspace or choose a different server name below.")]
    return [("text", f"The server name {n} is not available. Choose a different server name, or try again later.")]


def render_segments(segments):
    return "".join(esc(s[1]) if s[0] == "text" else f'<a href="{esc(s[1])}">{esc(s[2])}</a>' for s in segments)


def collision_message(kind, name, expires=None):
    """collision_segments as HTML (escaped here)."""
    return render_segments(collision_segments(kind, name, expires))


INVALID_NAME = "Invalid server name (lower case letters, digits, _ and -)."


def render_add_form(csrf_field, values=None, error=None, lab_choice=True):
    """Add server, with non-secret fields kept after an error. Never takes
    or shows a password. error is trusted HTML from collision_message, or
    plain text that is escaped here. lab_choice: the "lab server" box, in
    testing mode only (a release has no lab servers, 2026-12-01)."""

    v = values or {}
    invalid = ' aria-invalid="true" aria-describedby="name-error"' if error else ""
    banner = f'<p class="notice error" role="alert" id="name-error">{error}</p>' if error else ""
    lab = " checked" if v.get("lab") else ""
    save = " checked" if v.get("save") else ""
    return (f'{banner}<form method="post" action="/servers/scan">{csrf_field}'
            f'<label>Name <input name="name" pattern="[a-z0-9][a-z0-9_-]{{0,63}}" required '
            f'value="{esc(v.get("name"))}"{invalid}></label>'
            f'<label>Host <input name="host" required value="{esc(v.get("host"))}"></label>'
            f'<label>Port <input name="port" type="number" value="{esc(v.get("port") or 22)}" min="1" '
            f'max="65535"></label>'
            f'<label>SSH user <input name="user" required value="{esc(v.get("user"))}"></label>'
            + (f'<label><input type="checkbox" name="lab" value="1"{lab}> lab server</label>' if lab_choice else '')
            + f'<label><input type="checkbox" name="save" value="1"{save}> Save this server for future use</label>'
            '<p class="hint">Not saved: DSSA installs a key for this setup only. It stops working after '
            '60 minutes, and DSSA removes it after a successful run, when you sign out or end access. '
            'Nothing is added to Saved servers.</p>'
            '<button>Read its host key</button></form>')
