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
