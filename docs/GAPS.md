# DSSA review gaps

- [LOW] Pending-cleanup browser verification covered light rendering,
  light and dark CSS contrast, keyboard focus, and pure HTML submission.
  Browser dark-mode emulation, a browser session with JavaScript disabled,
  and live screen-reader announcements remain unverified.

- [LOW] Pending-cleanup copy promises a retry every 60 seconds. The
  sweeper sleeps for 60 seconds after a pass, so slow SSH attempts or
  several pending entries can make an individual retry take longer.
  Use approximate timing in the UI. See `bridge/webui/app.py` at `serve`.

- [LOW] A server-rendered workspace flash is in the reading order but is
  not a Tab stop. ARIA roles do not guarantee announcement on full-page
  navigation. Verify the no-JavaScript reading order and actual behavior
  with assistive technology during UI acceptance.

- [LOW] SSH enrollment can return a shell-specific exit code when it cannot
  open the lock file. The append subshell's redirection runs before its
  explicit exit-3 handler. With a read-only `~/.ssh` and no lock file, dash
  returned 2 and bash returned 1. Both preserved the key file's bytes and
  inode, and enrollment rejects either nonzero status. See
  `bridge/webui/enrol.py` at `_append_command`.

- [LOW] After a retry where the server confirms the temporary key is still
  installed, the flash says so, but the Workspace row keeps the spec's
  `pending` sub-state copy ("Remote key removal was not confirmed"). The
  spec has no key-present row state. Consider one, or neutral row copy.
  See `bridge/webui/pending_cleanup_view.py` in `STATES`.

- [LOW] The aaPanel setup log says the password is set even though an
  exit-zero refusal is possible. Use “password submitted, login unconfirmed”
  in `aapanel_configure_access` to match the access record.

- [LOW] Apply validates the approved plan hash and current definition digests.
  `check_approval` could also repeat the installer disclosure check to reject
  an unexpired approval minted by older code against the same definition.
  Re-plan and approve again when carrying an approval across this change.

- [LOW] Web UI browser acceptance deferred a sticky catalog selection panel,
  a clearer return link from completed plans, consistent spacing between
  cards, and minor form layout polish.

- [LOW] The Web UI theme adopts the design preview's sidebar and palette.
  The preview's brand block and current-page navigation styling remain
  visual polish items.
