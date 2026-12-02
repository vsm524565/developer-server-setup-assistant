# Panel credentials through the DSSA report (2026-12-01)

The owner of a panel install gets everything from the run's saved report:
the verified login URL and username on the report, the password through an
owner-only Secret Share link. Saved servers and temporary connections work
the same way.

## What the report shows

| Panel | URL | Username | Checked before it is shown |
| --- | --- | --- | --- |
| aaPanel | `https://<server>:<vendor port>/aapanel` | `aapanel` | port, entrance and username read back; HTTPS page on loopback |
| CyberPanel | `https://<server>:8090/` | `admin` | the administrator exists; a real sign-in on loopback succeeds |

Anyone who may see the plan sees the URL and username. Only the user who
applied the plan sees the password link, with its **expiry** and **reveal
limit** beside it. The password is never on the report, in run output or in
the audit log; the audit records only the link's state. The link is kept
only in the owner's private record under the web UI's home.

## The Secret Share link

- Service: `https://secret.vivekshyamm.com` (`bridge/webui/secret_share.py`).
  The hostname `secre.vivekshyamm.com` resolves to the same address but
  presents a certificate for `*.dotspeaks.com`, so DSSA refuses it.
- Each link asks for `ttl: 86400` (24 hours) and `revealLimit: 10`.
- Checked on 2026-12-01 against the service's source (`secret-share`,
  commit ecfc4e9): the TTL must be one of 300/3600/86400/604800 s; the reveal
  limit must be 1-100; expiry is checked on every operation; each reveal
  decrements the shared count inside one SQLite write transaction. With a
  controlled clock, a 24-hour, 10-reveal secret allowed exactly 10 reveals
  (the 11th: `redeemed`) and expired at exactly 24 hours. The live service
  refused `revealLimit: 101` and `ttl: 86401` (requests that create nothing)
  and serves the same client scripts as the source.

## Flow

1. Apply: a one-use RSA key is prepared for the plan's owner when the plan
   installs aaPanel or CyberPanel (`App.share_env`).
2. On the server, once the panel's login is verified and published, the
   root-only password file is sealed to that key (`runner_run`,
   `_runner_seal`) and returned once as the private result `panel-secret.enc`.
3. The web UI decrypts it in memory, encrypts it in Secret Share's v1
   format and posts it (`ShareStore.complete`).

## When the link fails or expires

The report says what happened (failed with the reason, expired on a date,
or being made). The recorded owner can make a new link:

- allowed when the link failed, expired, or the service no longer offers it
  (all reveals used, revoked); a link the service still offers, or that it
  cannot confirm, is never replaced;
- through a connection the owner chooses now: a saved server, or one of the
  owner's own temporary connections that stays valid for at least
  `TEMP_MARGIN`, whose pinned host key is the plan's. After a successful
  Apply a temporary connection ends, so the owner connects again ("this
  setup only" is enough) and picks that connection. The original plan keeps
  its owner and binding; nothing is rebound;
- a matching host key alone does not authorize: the connection's owner,
  validity and pinning are checked when it is listed, before the new key is
  made, and again under the web UI's lock right before the run starts (the
  run is authorized by `ssh-keygen`, as approval is; the listing reads
  known_hosts in Python so the report starts no process);
- the connection is held against cleanup from the choice until the run
  ends (an action count, then the running job);
- runs `dssa-run.sh share` with the plan's pinned host key: the server seals
  the **stored** password again (`runner_share`); it never sets a new one,
  so a working panel password is never rotated;
- a failure after the new key is made (connection changed, key changed, the
  run could not start, no envelope came back) retires the key, so a late
  envelope can never be opened;
- the earlier link and its revocation token are dropped from the record;
  the history keeps only its state and expiry;
- a share run is only its starter's: lists, its page, polling and terminal
  input, in the Python pages and the API.

## Set up panel access (2026-12-02)

A panel this plan installed whose access step did not run or did not finish
(its report has no login) shows **Set up panel access** to the install's
owner: the share record's owner, else the plan's approver. Through a
connection the owner chooses now (same rules as a new password link: the
owner's, valid, the plan's pinned host key, re-checked right before the
run, held until it ends), `dssa-run.sh access` runs `runner_access` on the
server: the panel's own access step (aaPanel bt 6/5/28 or CyberPanel's
adminPass and sign-in), then the verified login is added to that run's
report on the server and here, and the password is sealed for a new
owner-only link (24 hours, 10 reveals). A DSSA password already stored on
the server is reused; otherwise DSSA sets its own and the installer's
default password stops working. Nothing is published unless the result is
verified. The access run is only its starter's to see.

## Restarts and several controllers

Records change under a per-plan file lock as well as the process's lock.
Every controller holds a shared lock on the share folder while it runs. At
start a controller that can take that lock exclusively is alone, and only
then marks links left pending or half made as failed ("interrupted"),
deleting their keys; with another controller running they may be its runs
in progress, so nothing is touched.

## CyberPanel access (`backend/linux/engine/hooks/cyberpanel.sh`)

`cyberpanel_configure_access` runs after the vendor installer:

1. The administrator `admin` must exist in CyberPanel's database (read with
   the panel's own Python and Django models). If it is absent, DSSA sets
   no password, withholds access and fails the step; resetting a password
   cannot create a missing account. The earlier missing-administrator claim
   for plan `35577928` was not substantiated: the browser test omitted input
   events required by Angular. On 2026-12-02 the existing account and login
   were verified; no account repair was needed.
2. A generated password, root-only in `/root/.dssa/cyberpanel-password`
   (reused, never rotated), is set with the vendor's `adminPass.py
   --password-file`, or, on panels without that flag, with the same vendor
   functions (`hash_password`, `generateToken`) reading that file. It is
   never on a command line.
3. A real sign-in on `https://127.0.0.1:8090/verifyLogin` (CSRF cookie and
   header, Referer; the password only on curl's stdin) must answer
   `loginStatus: 1`.
4. Only then is the login published (`cyberpanel-access.json`) and copied
   into the run summary.

CyberPanel's own `/etc/cyberpanel/adminPass` keeps the installer's random
password, which no longer signs in after step 2.


## Live acceptance (2026-12-02)

At checkpoint `ba95f72`, fresh AlmaLinux 10.3 x86_64 CyberPanel Apply
`360162d0-3fec-45a6-8d52-49e32cb0fd91` (job `ea1a36c554f139fc`) exited 0,
passed verification and recorded installation. The owner opened the report,
revealed the password through Secret Share, and signed in to `/base/`.
The report displayed expiry and a 10-reveal limit. Target/controller scans
checked 143 DSSA files with zero credential matches and zero unreadable files.
Evidence: `/home/vivek/dssa-lab-evidence/cyberpanel-final-20261202/results.json`.

Saved-server and temporary aaPanel report/reveal/login flows, plus recovery
through a new temporary connection after cleanup, passed in
`/home/vivek/dssa-lab-evidence/panel-recovery-live-20261201/results.json`.
Recovery did not rotate the password; exactly 10 reveals exhausted the test link.
An actual isolated-lab restart retired controlled pending/creating records,
deleted their keys and preserved real records. Controlled network-delivery
failure was recoverable; these were fault-injection checks, not failures of
real password deliveries. Evidence:
`/home/vivek/dssa-lab-evidence/panel-recovery-resume-20261202/restart-failure-checks.json`.
Vivek accepted 24-hour expiry from existing Secret Share tests; no live
24-hour wait is required. These results do not change support flags or
constitute production-cutover approval.

## Exact-scope promotion checkpoint

Source support now includes aaPanel `debian13-vendor-installer` and
`rocky102-vendor-installer`, and CyberPanel `almalinux103-vendor-installer`
(x86_64 only). Broad draft fallbacks are unchanged. The aaPanel exact-build
allowlist, disclosures, typed acceptance and release-mode draft rejection
remain in force. Promotion uses the acceptance evidence above; no duplicate
installation is required. Production deployment remains owner-gated.
