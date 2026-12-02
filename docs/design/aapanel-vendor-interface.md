# aaPanel access interface evidence

DSSA baseline is `architecture/layered-platform` at `d3222a3`.
Evidence below was observed in public vendor source or documentation. No
vendor command was executed and no installed release was inspected.
The source revision is aaPanel/aaPanel commit
`38bf35903b37b50d9654f47c4ad904ca3369715f`. The vendor FAQ is unversioned.

## Setters

| Field | Observed vendor evidence | DSSA use and limits |
| --- | --- | --- |
| Password | The FAQ documents `bt 5`. The wrapper dispatches numeric operations to `tools.py cli`; operation 5 reads a line from stdin and calls the password setter. The setter **prints the new password** in CLI mode. | A root-only file redirected to stdin without a PTY is a source-backed candidate. Discard both output streams on the target before DSSA captures them, disable tracing for secret-handling operations, and emit fixed safe diagnostics. The direct `tools.py panel` entry reads the password from argv and is excluded. |
| Username | The FAQ documents `bt 6`; operation 6 reads stdin and updates the panel user. | Supply the desired non-secret value `aapanel` through stdin. Verify the installed version and read-back before publishing it. |
| Port | The FAQ documents `bt 8`; operation 8 reads stdin, validates the port, writes `data/port.pl`, changes firewall rules and reloads the panel. | Supply `8083` only when the vendor firewall changes are within the approved install scope. Confirm listener and application response independently. |
| Entrance | The FAQ documents `bt 28`; operation 28 reads stdin, validates the entrance, writes `data/admin_path.pl` and restarts the panel. | `/aapanel` is a candidate input. Acceptance and application reachability are unverified for installed releases. |

Sources: [Vendor FAQ](https://www.aapanel.com/docs/faq/Panel_Related.html),
[pinned wrapper](https://github.com/aaPanel/aaPanel/blob/38bf35903b37b50d9654f47c4ad904ca3369715f/init.sh),
[pinned setter and CLI dispatch](https://github.com/aaPanel/aaPanel/blob/38bf35903b37b50d9654f47c4ad904ca3369715f/tools.py).

## Read-back and failure signals

- **Observed:** The wrapper reads port and entrance from
  `/www/server/panel/data/port.pl` and `data/admin_path.pl`.
  Reading those individual fields is an inferred DSSA adapter, subject to
  version confirmation. The wrapper also reads panel SSL state.
- **Observed:** The username setter reads the account from the vendor's user
  store. The `tools.py username` entry invokes a routine that can change a
  default username. Do not use it for verification or adoption. A supported
  non-mutating username getter remains unverified. Exclude `bt default`;
  its output includes credentials.
- **Observed:** Validation failures can print an error and return without
  an explicit nonzero exit. A zero exit status or success-looking text
  does not establish a change. Require non-secret configuration read-back
  and an aaPanel-specific endpoint check. Verify generated-password login
  on an approved disposable lab without retaining the secret in evidence.
  No stable machine-readable failure contract was established.

Sources: [Pinned wrapper, default branch](https://github.com/aaPanel/aaPanel/blob/38bf35903b37b50d9654f47c4ad904ca3369715f/init.sh),
[pinned username routine and CLI branches](https://github.com/aaPanel/aaPanel/blob/38bf35903b37b50d9654f47c4ad904ca3369715f/tools.py).

## Coverage and fixture contract

The source revision is not mapped to an installed aaPanel version on either
DSSA apt or dnf variants. No VM was checked. Record the exact installed
versions, test the stdin and output boundary, confirm read-only access to
all three fields, verify the login and scheme, and observe failure behavior
on an approved disposable target for each family before enabling it.

Fixtures may model the observed stdin interface, plaintext output on success,
a refusal with exit 0, and port or entrance mismatch. Assert that no password
reaches argv, exported environment, or DSSA logs, journals, summaries, job
output or HTML. Fixtures do not establish installed-version compatibility.

## Lab observations (2026-11-28)

Observed on the DSSA lab VMs `ubuntu24` (Ubuntu 24.04, apt) and `alma10`
(AlmaLinux 10.3, dnf). Each VM was restored to a clean panel snapshot and
installed by DSSA with the gate closed. Only counts, exit codes, hashes and
shapes were recorded: no password, entrance token, login URL or raw vendor
output.

| Item | ubuntu24 | alma10 |
| --- | --- | --- |
| Installer | `install_panel_en.sh`, 92,277 bytes, `sha256:e4d24d13…eea2a` | same |
| Release | `g.version = '8.0.8'` in `class/common.py` | same |
| `bt` | `/usr/bin/bt` resolves to `/etc/init.d/bt`, `b38f62e7…0b50e` (equal to `panel/init.sh`) | same |
| `tools.py` | `23aefe9c…2acc1` | same |
| Port | vendor-selected, single line (11749) | vendor-selected, single line (19025) |
| Listener | process `webserver`, cwd under the panel folder | process `BT-Panel`, cwd under the panel folder |
| Loopback | HTTPS (`data/ssl.pl` present); 200 with an aaPanel page only for a browser User-Agent | same |
| Trial result | 16 of 16 checks passed | all approved checks passed (two probe failures fixed and re-run) |

- **bt 6, 5 and 28** each read one stdin line, with no TTY, in their own
  session. Exit-zero refusals (`/ab` for 28, `ab` for 6) left the setting
  unchanged.
- **bt 5** printed the password on one output line; it was discarded on
  the server. The password appeared 0 times in process arguments or
  environments, in the panel's logs and data, `/var/log` and the journal.
- **Username:** `users.username` for `id = 1` in `data/default.db`, read
  with SQLite `mode=ro`, changes nothing (database hash unchanged) and shows
  `aapanel` after bt 6. The reserved-entrance list does not hold `/aapanel`.
- **Non-browser clients** get a generic `404 Not Found` on every path, so
  DSSA's check sends a fixed browser User-Agent.
- **Login (2026-11-28):** Vivek signed in by hand as `aapanel` with the
  stored generated password on both VMs, from the laptop at
  `https://<VM>:<vendor port>/aapanel`, and the panel worked normally. Only
  the result was recorded. Both panel ports were reachable through the
  firewall (ufw on ubuntu24, firewalld on alma10).
- **Unverified:** on alma10, the loopback response of the original entrance
  was not checked with a browser User-Agent.

## Build pinning removed (2026-12-02)

The access step no longer requires an allowlisted OS release and exact
`bt`/`tools.py` hashes. aaPanel republished 8.0.8 with a different
`tools.py` (same `init.sh`, same operations 5, 6 and 28) and the pin refused
a correct Ubuntu 24.04 install, so no password link was made. Now the access
step runs wherever a supported variant installed aaPanel and the vendor's
`bt` and `tools.py` exist; it still sets the login only through bt 6, 5 and
28 (never bt 8), reads every field back, checks the HTTPS login page, and
publishes the login and password link only when every result is right. The
OS scope is decided by the definition's supported variants. The allowlist
text below is history.

## Adapter contract (aaPanel 8.0.8, operations 5, 6 and 28)

`aapanel_configure_access` in `backend/linux/engine/hooks/components.sh`:

- runs only for an allowlisted OS (ID plus the exact VERSION_ID: an untested
  minor release never matches) and the hash pair of the resolved `bt` and
  `tools.py`; it runs that resolved wrapper by absolute path and never runs
  bt 8;
- on a gate miss, removes any earlier access record and changes nothing else;
- feeds the root-only password file to bt 5 as stdin under `setsid`, with
  tracing off and all vendor output discarded;
- fails closed on a missing, malformed or mismatched port, entrance or
  username read-back, including any byte outside printable ASCII (a NUL
  would otherwise be dropped silently) and a port with a leading zero
  (parsed as decimal only);
- waits, within a bounded deadline, for a complete transfer (curl exit 0),
  HTTP 200 and the page marker on `https://127.0.0.1:<port>/aapanel`. The
  request uses no curl config file (`-q`) and no proxy (proxy variables
  cleared, `--noproxy '*'`), only the expected scheme, a fixed browser
  User-Agent and no redirects, and the body is discarded;
- publishes the access details (scheme `https`, the read-back
  vendor-selected port, `/aapanel`, `aapanel`) only when the port,
  entrance, username and HTTPS page checks all pass; otherwise it lists
  what was withheld. The password is always recorded as unconfirmed.
  `apply_plan` copies a published login into the aaPanel result of the run
  summary (`aapanel_published_access`, never the password file), and the
  Web UI shows it on the owner's saved run report with the address of that
  plan's own connection, read from the local audit (2026-11-30).

Allowlist entries. **Ubuntu 24.04 is active** since 2026-11-28 (Vivek's
approval, before its first enabled lab run). First enabled run, 2026-11-28,
plan `50264ace-d931-4bfa-adf8-10ed3531770f` on a clean `ubuntu24` snapshot:
exit 0, installer output suppressed, password generated root-only, bt 6/5/28
applied, loopback page verified over HTTPS, access details withheld for the
vendor-selected port; 0 credential matches in the saved run files. Vivek
then signed in by hand with the DSSA-stored password (login OK). The
server-side access record was not read back separately.

**AlmaLinux 10.3 is active** since 2026-11-28 (Vivek's approval, before its
first enabled lab run, chosen ahead of a separate Codex review of the dnf
disclosure). First enabled run, 2026-11-28, plan
`e6ed1d19-42a6-4226-a722-367dfc31680a` on a clean `alma10` snapshot: the
plan carried the dnf disclosure (equal to the definition variant's) and was
approved, so the `aapanel-host-changes` acceptance was typed; exit 0,
installer output suppressed, bt 6/5/28 applied, loopback page verified over
HTTPS; 0 credential matches in the saved run files. The access record shows
port false (vendor-selected), entrance, username and endpoint true,
password false, published false, withheld `["port"]`; the password file is
`600 root`, 25 bytes. Afterwards SELinux was Permissive and firewalld listed
20, 21, 22, 80, 443, the panel port and 39000-40000/tcp, exactly as
disclosed. Vivek then signed in by hand with the DSSA-stored password
(login OK). The active entries in `_aapanel_verified_builds`:

```
ubuntu 24.04 b38f62e70ee7a2ae2c1e0cb902af9f5f92c191223bece0594bf848bdc500b50e 23aefe9cfd041305c5a3b9c7caf3641ffc7d7012b5216c309a64e2280fc2acc1 5,6,28
almalinux 10.3 b38f62e70ee7a2ae2c1e0cb902af9f5f92c191223bece0594bf848bdc500b50e 23aefe9cfd041305c5a3b9c7caf3641ffc7d7012b5216c309a64e2280fc2acc1 5,6,28
ubuntu 22.04 b38f62e70ee7a2ae2c1e0cb902af9f5f92c191223bece0594bf848bdc500b50e 23aefe9cfd041305c5a3b9c7caf3641ffc7d7012b5216c309a64e2280fc2acc1 5,6,28
ubuntu 26.04 b38f62e70ee7a2ae2c1e0cb902af9f5f92c191223bece0594bf848bdc500b50e 23aefe9cfd041305c5a3b9c7caf3641ffc7d7012b5216c309a64e2280fc2acc1 5,6,28
debian 13 b38f62e70ee7a2ae2c1e0cb902af9f5f92c191223bece0594bf848bdc500b50e 23aefe9cfd041305c5a3b9c7caf3641ffc7d7012b5216c309a64e2280fc2acc1 5,6,28
rocky 10.2 b38f62e70ee7a2ae2c1e0cb902af9f5f92c191223bece0594bf848bdc500b50e 23aefe9cfd041305c5a3b9c7caf3641ffc7d7012b5216c309a64e2280fc2acc1 5,6,28
```

**Ubuntu 22.04, Ubuntu 26.04, Debian 13 and Rocky 10.2 are active** since
2026-11-30 (Vivek's approval, after the evidence below). Each VM was
restored to a clean snapshot (`pre-dssa-complete`, as-is,
`dssa-panel-resources-ready-20261122`, `BASELINE-CLEAN`) and installed by
DSSA with the gate closed (plans `837dd5f3…`, `f3666194…`, `f3f15570…`,
`2eadcd61…`; exit 0, "access setup skipped"). Only counts, exit codes,
hashes and shapes were recorded.

| Item | ubuntu22 | ubuntu26 | debian13 | rocky10 |
| --- | --- | --- | --- | --- |
| Release | 8.0.8 | 8.0.8 | 8.0.8 | 8.0.8 |
| `bt` / `tools.py` | `b38f62e7…` / `23aefe9c…` | same | same | same |
| Listener | `webserver` | `webserver` | `webserver` | `BT-Panel` |
| `data/ssl.pl` | present | present | present | present |

`aapanel_configure_access` from this tree then ran as root on each
installed VM with the allowlist widened for that run only: exit 0, a
25-byte `600 root` password file, bt 6/5/28 applied, port, entrance and
username read back (`users.username` = `aapanel`), loopback HTTPS 200 with
the page marker on `/aapanel`, record `published: true` (endpoint,
entrance, port and username true; password false). The same page answered
200 with the marker from the laptop on each vendor-selected port (ufw on
the Ubuntu VMs, firewalld on rocky10). The password appeared 0 times in
`/var/log`, the panel's logs and data, the journal since the run, and all
process arguments and environments. The exit-zero refusal probes (`/ab`,
`ab`) were not repeated; the vendor code is hash-identical. **Not yet
done:** a hand login with the stored password on these four builds, and a
first full DSSA Apply with the entries enabled.

## Supported scope (panel hold closure, 2026-12-01)

Only releases with a first enabled DSSA Apply and an operator hand login
are supported. Each supported release is also on the allowlist above:

| Variant | Releases | Support |
| --- | --- | --- |
| `ubuntu2404-vendor-installer` | Ubuntu 24.04 | supported, with an apt host-change disclosure |
| `debian13-vendor-installer` | Debian 13 x86_64 | supported; report/reveal/login passed |
| `apt-vendor-installer` | Ubuntu 22.04, 24.04, 26.04; Debian 12, 13 | draft (unchanged fallback; exact supported matches take precedence) |
| `almalinux103-vendor-installer` | AlmaLinux 10.3 | supported, dnf disclosure |
| `rocky102-vendor-installer` | Rocky 10.2 x86_64 | supported; report/reveal/login passed |
| `dnf-vendor-installer` | AlmaLinux/Rocky 9 and 10 | draft (unchanged fallback; exact supported matches take precedence) |

The Ubuntu 24.04 disclosure states what was observed there (ufw stayed
active and the panel port was reachable from another host) and that the
firewall rules were not compared before and after; approval needs
`aapanel-host-changes` typed. Debian 13 and Rocky 10.2 passed enabled Apply,
Secret Share reveal and hand login; their exact variants are supported.
Ubuntu 22.04/26.04 remain draft. Debian 12 is not allowlisted. The
allowlist was not changed; `tests/backend/test_aapanel_promotion.py` keeps
every supported release on it.

## Required before enabling

- **Page marker (observed, 2026-11-28):** one approved, read-only loopback
  HTTPS GET with the adapter's browser User-Agent returned HTTP 200 and the
  title `<title>aaPanel Linux panel</title>` on both ubuntu24 and alma10
  (curl exit 0 on alma10). It is the shared constant
  `DSSA_AAPANEL_PAGE_MARKER`; an empty marker refuses the run before any
  password is created or any setter runs.
- **dnf disclosure before Apply (done, 2026-11-28):** the dnf variant's
  `install_disclosure` names the observed changes (SELinux from Enforcing
  to Permissive; firewalld ports 20, 21, 22, 80, 443, the panel port and
  39000-40000/tcp). The plan shows it as a reason and in the step details;
  approval then needs `aapanel-host-changes` typed, in the command line and
  the web UI alike (`bridge/components/risk.py`). The disclosure is in the
  plan document, so the acceptance is bound to the plan's hash, and
  preflight (`disclosure_mismatches`) refuses a plan whose disclosure is
  missing, altered or not declared by the selected definition variant. On
  ubuntu24, ufw stayed active; its rules were not compared before and after.
- **Login:** done by hand on ubuntu24 and alma10 (see the lab
  observations); still to do on ubuntu22, ubuntu26, debian13 and rocky10. Repeat it by hand after the first DSSA run with an entry
  enabled; DSSA itself still records the password as unconfirmed.
- **bt 8** (port 8083 with vendor firewall changes), and the 8083 conflict
  that comes with it, needs its own approval and lab evidence.
- **Service identity:** the listener's process name differs (`webserver`,
  `BT-Panel`). DSSA checks the loopback page, not a process name or a
  systemd unit (`systemctl is-active bt` reported inactive while the panel
  listened).
