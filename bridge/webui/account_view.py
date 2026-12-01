"""The signed-in user's own password page (/account/password).

Accounts are added, reset and removed on the master's command line only
(owner decision, 2026-12-01). Here a user changes their own password; a
user added or reset on the command line is sent here first and can use
nothing else until the new password is set.
"""

from html import escape

from bridge.webui.auth import MIN_PASSWORD

PATH = "/account/password"
# What a user who must change their password may still reach.
ALLOWED_WHILE_FORCED = (PATH, "/logout")


def form(csrf_field, forced, error=""):
    note = ('<p class="warn" role="status">Choose your own password before you continue. '
            'The one you were given works only for this first sign-in.</p>' if forced else "")
    alert = f'<p class="error" role="alert">{escape(error)}</p>' if error else ""
    return (f'{note}{alert}<form method="post" action="{PATH}">{csrf_field}'
            '<label>Current password <input type="password" name="current" '
            'autocomplete="current-password" required></label>'
            f'<label>New password (at least {MIN_PASSWORD} characters) <input type="password" name="new" '
            f'autocomplete="new-password" minlength="{MIN_PASSWORD}" required></label>'
            '<label>New password again <input type="password" name="again" '
            f'autocomplete="new-password" minlength="{MIN_PASSWORD}" required></label>'
            '<button>Change password</button></form>'
            '<p class="hint">Changing it signs you out everywhere else. '
            'Adding or removing users is done on the DSSA controller\'s command line.</p>')


def blocked(session, path):
    """True when a forced change must happen before this request."""

    return bool(session and session.get("must_change")) and path not in ALLOWED_WHILE_FORCED
