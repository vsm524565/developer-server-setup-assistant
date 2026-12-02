# DSSA review gaps

- [LOW] Production :8443 and staging :8444 use the same host and session
  cookie name. Browser cookies are not isolated by port, so signing into
  one instance replaces the browser cookie used for the other. Account
  passwords are unchanged. Use separate hostnames for simultaneous sessions.

- [RESOLVED 2026-12-02] Waiting terminal jobs now have
  an owner-only Stop control (pages/API/Node, CSRF-protected). It terminates
  the local process group and waits for confirmed completion, including
  descendants retaining stdout. A remote installer may continue: Report is
  required before retrying; cancellation never claims rollback. Automated
  real-process and owner-boundary tests cover the former indefinite wait.
  Live staging Stop returned exit -15 before sudo input; a separate Git
  verification completed with exit 0 and no package changes.

- [RESOLVED 2026-12-02] Native Node completed/historical reports, Secret Share
  recovery and Batch form/detail/actions replace HTML forwarding. Custom
  known_hosts and non-default SSH-port recovery checks now use the same
  identity and pin file for authorization and launch. Node share-body and
  Stop CSRF regressions are present. Checkpoint `7828d7c` passed bounded
  staging acceptance and production cutover (17/17 HTTPS checks); the owner
  signed in on production. See docs/releases/0.5.0.md for coverage limits.

- [LOW] Live browser screenshot capture and keyboard submission automation
  timed out. Local keyboard checks and 28 live light/dark desktop/mobile
  DOM layout checks passed; no live screenshot visual-review claim is made.

- [LOW] Recovery pin validation invokes ssh-keygen while holding App.lock.
  Subprocess deadlines bound the wait, but slow key reads can delay other
  requests. A separately reviewed lock-scope refactor remains deferred.

- [LOW] Recovery review discovery emits ResourceWarning for unclosed file
  handles after adding ShareStore controller locks. Ensure App test teardown
  explicitly detaches the store; retain locks for the live controller lifetime.

- [RESOLVED 2026-12-02] Panel password-link recovery: saved-server and
  temporary aaPanel report/reveal/login passed, including renewal through
  a new temporary connection after cleanup without password rotation.
  Restart fault injection retired pending/creating records with no keys and
  preserved real records; controlled network-delivery failure allowed renewal.
  See docs/design/panel-credentials.md for the evidence paths. The owner
  accepted existing Secret Share expiry tests; no live 24-hour wait is pending.

- [RESOLVED 2026-12-02] CyberPanel credentials: fresh AlmaLinux 10.3 Apply
  `360162d0-3fec-45a6-8d52-49e32cb0fd91` passed installation, verification,
  report -> Secret Share reveal -> browser sign-in. No missing administrator
  was established; the earlier browser test omitted Angular input events.
  Scans found zero credential matches in 143 DSSA files. CyberPanel's own
  /etc/cyberpanel/adminPass retains the installer password after DSSA sets its
  own; explaining that stale vendor file remains a LOW documentation follow-up.

- [LOW] The assignment named https://secre.vivekshyamm.com. That name
  presents a *.dotspeaks.com certificate, so DSSA keeps
  https://secret.vivekshyamm.com (its own certificate). Confirm the name.

- [LOW] The report shows a link's reveal limit, not how many reveals are
  left; the service's status call only answers for the renewal check.

- [RESOLVED 2026-12-02] Exact-scope source promotions: aaPanel Debian 13
  and Rocky 10.2, and CyberPanel AlmaLinux 10.3, passed full Apply and
  report/reveal/login. Broader draft fallbacks and MongoDB Debian 12 remain
  draft. No production cutover is implied. Ubuntu 24.04 ufw before/after
  comparison remains an unrecorded LOW evidence gap.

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
