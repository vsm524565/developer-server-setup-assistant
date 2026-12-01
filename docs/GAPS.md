# DSSA review gaps

- [MEDIUM] A web UI run that waits for terminal input has no time limit.
  DSSA's runner and jobs (`bridge/webui/jobs.py`, `dssa-run.sh`) never end
  an idle run, so it depends on the server's sudo password timeout. On
  lab VM 192.168.56.110 (Ubuntu 24.04) `sudo -p PROMPT: true` with no input
  was still waiting after 9 min 52 s (reproduced 2026-12-01), and a step-4
  verification run waited past 10 minutes until its controller-side SSH was
  stopped. While it waits the server counts as running: End access answers
  "busy" and the temporary-access sweeper cannot end it. Nothing runs as
  root before the password. Needs a decision: an input-wait limit in the
  runner, a Stop control for the run's owner, or both.

- [LOW] Recovery review discovery emits ResourceWarning for unclosed file
  handles after adding ShareStore controller locks. Ensure App test teardown
  explicitly detaches the store; retain locks for the live controller lifetime.

- [MEDIUM] Panel password-link recovery (implemented 2026-12-01, not yet
  verified live): the recorded owner picks a saved server or one of their
  own live temporary connections whose pinned host key is the plan's; the
  original plan is not rebound; ownership, validity and pinning are checked
  again right before the share run, which holds the connection. Still to
  verify in a browser after an owner-approved deployment: reconnect ->
  report -> new link -> reveal -> panel sign-in.

- [MEDIUM] Panel credentials (2026-12-01) are verified with a stand-in
  CyberPanel and a local Secret Share fixture only. Still live: the
  CyberPanel administrator check, password set and loopback sign-in on a
  real panel (Ubuntu and AlmaLinux); a saved-server Apply that makes a link;
  the report -> reveal -> panel sign-in browser flow; and a renewal after a
  failed or expired link. CyberPanel's own /etc/cyberpanel/adminPass keeps
  the installer's password, which no longer signs in after DSSA sets its
  own; decide whether to say so on the server as well.

- [LOW] The assignment named https://secre.vivekshyamm.com. That name
  presents a *.dotspeaks.com certificate, so DSSA keeps
  https://secret.vivekshyamm.com (its own certificate). Confirm the name.

- [LOW] The report shows a link's reveal limit, not how many reveals are
  left; the service's status call only answers for the renewal check.

- [LOW] Panel hold closure (2026-12-01) still to observe: aaPanel's first
  enabled Apply and hand login on Debian 13 and Rocky 10.2 (and later
  Ubuntu 22.04/26.04) before their exact variants are promoted; a ufw rule
  comparison on Ubuntu 24.04; a CyberPanel install on AlmaLinux (its dnf
  variant stays draft) and on Ubuntu 22.04 and 26.04 (promoted with the apt
  group on the Ubuntu 24.04 evidence). Record plan IDs in the matrix.

- [LOW] CyberPanel's installer output redaction hides whole lines with
  `IDENTIFIED BY` and values after `password`/`passwd`/`pass` labels. A
  command-line form such as `mysql -uroot -pSECRET` is not matched. No such
  line was observed; extend the filter if a lab run shows one.

- [LOW] MongoDB `debian12-vendor` is deferred future scope (owner decision
  2026-12-01): it stays draft and is stripped from releases until a Debian
  12 lab run covers its repository (`repo.mongodb.org/apt/debian`).

- [LOW] `backend/linux/engine/update.sh` still streams package upgrade
  output. Review whether OpenLiteSpeed or Elasticsearch upgrade scripts
  can emit credentials before claiming upgrade-output confidentiality;
  the current suppression covers fresh package installation only.

- [LOW] OpenLiteSpeed RPM installation output is suppressed defensively.
  The observed credential disclosure was from its Ubuntu deb post-install
  script. Verify the RPM's credential output and storage behavior without
  recording generated credentials; mocked suppression is not live evidence.

- [LOW] OpenLiteSpeed's EL variants retain the lab-verified `lsws.service`.
  The Ubuntu package uses canonical `lshttpd.service` with `lsws.service`
  as an alias. Confirm the EL package's canonical unit before changing its
  existing service handling; this Ubuntu fix does not broaden EL support.

- [LOW] Plesk 18.0.82 reached the accepted administrator/license handoff,
  but its vendor installer left the legacy `/usr/bin/composer` wrapper
  broken after a download-size mismatch. The PHP Composer extension is
  installed and its Composer 2.8.12 works with Plesk's PHP runtimes;
  bare shell Composer also needs a PHP executable on PATH. Accept the panel
  installation boundary only; general shell Composer and post-license
  domain integration are not established by that acceptance.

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

- [LOW] Release mode refuses approval and apply of a plan made in testing
  mode with drafts allowed, but still lets its owner run Report or Resume
  rollback on it. Both only read or undo an earlier run; keep them unless a
  release must hide every testing-mode run (2026-12-01 review).

- [LOW] `docs/webui/package-release.sh` runs the Bash definition validator
  on the packaged definitions, but its tests only reach a failure through
  the Python validator. Add a case that only the Bash validator rejects if
  the two validators ever drift.
