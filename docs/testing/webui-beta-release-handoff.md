# DSSA Web UI beta and release handoff

## Current release standing (2026-12-02)

The release-mode 0.5.0 checkpoint `7828d7c` is deployed to the controller's
production :8443 and staging :8444. The package contains 39
applications and 96 supported variants, with no drafts shipped. aaPanel's
exact Debian 13/Rocky 10.2 scopes and CyberPanel's exact AlmaLinux 10.3 scope
passed full Web UI Apply, report, Secret Share reveal and panel sign-in.
The earlier CyberPanel missing-administrator claim was a browser-input test
error; see [panel credentials](../design/panel-credentials.md).

Node-native completed/historical reports, Secret Share recovery and Batch,
an owner-only Stop control, and API-only bridge startup are deployed.
Local fixture browser checks cover keyboard
login, 28 light/dark desktop/mobile page layouts without viewport overflow,
and JavaScript-disabled catalog/password forms. Screenshot capture was not
available. Staging acceptance passed 28 layout/navigation checks, a real
Stop and verification run, Batch creation/approval, JavaScript-off rendering,
and controlled report-link state/ownership checks. Production HTTPS checks
passed 17/17; Vivek signed in and completed the required password change.
Live screenshot capture and keyboard automation remain browser-tool limits;
controlled display fixtures are not fresh panel installation evidence.
See [Node deployment](../webui/nodejs-deployment.md) and [gaps](../GAPS.md).

Production users and inventory were preserved at cutover; a subsequent
owner-approved account reset and password change restored Vivek's access.
The 0.4.0 service and pre-cutover state backup remain available for rollback.
Evidence: `/home/vivek/dssa-lab-evidence/production-cutover-20261202/results.json`
and `/home/vivek/dssa-lab-evidence/node-parity-final-20261202/live-acceptance.json`.
See [0.5.0 release notes](../releases/0.5.0.md) for the publication boundary.
No repeat panel installs are required solely to reconfirm accepted paths.

## Historical beta record (superseded planning notes)

The remaining sections preserve earlier proposals and observations. Their
old hold lists and proposed follow-ups are historical, not current release
blockers. Current definitions, acceptance evidence and the standing above
are authoritative.


Recorded against `architecture/layered-platform` at `592f383`. The private
pilot serves that theme revision. The beta ran on disposable DSSA VMs only.
This note records evidence and proposed work. No support flags changed.

## Resume here

1. Verify the exact approved promotion rows against the per-component saved
   results and the intended OS scope. The full approved 4.47 row list still
   needs to be supplied or reconstructed from the [4.47 lab guide](manual-4.47-components.md)
   and saved run records before broadening support.
2. Prepare a definitions-and-tests diff. Use Standalone Claude Code when
   available, or Antigravity → GPT for implementation. Codex reviews,
   runs full non-root backend discovery, and commits the scoped checkpoint.
3. Keep failing and verification-only variants draft. Use the visible Web UI
   on named disposable VMs for outstanding runs. Reuse or reinstall as
   needed, with no new snapshots by default.

## Proposed first promotion batch

| Scope | Proposal |
|---|---|
| Existing exact-match variants | Caddy on Ubuntu 22.04, Ubuntu 24.04 and Debian 13. MongoDB on Ubuntu 24.04. PHP 8.2 on Ubuntu 22.04. PHP 8.3 on Ubuntu 24.04 and Debian 13. PHP 8.4 on Ubuntu 22.04 and Debian 13. |
| OpenLiteSpeed EL10 | Add support for tested Rocky Linux 10.2 ahead of the EL10 draft fallback. |
| MySQL apt | Support Ubuntu 22.04 and 24.04. Keep Ubuntu 26.04 draft. Ubuntu 22.04 plan `538f048a-f81f-40f4-8442-251bdfd43d54` recorded installed and verified. |
| OS-repository variants | Apply family-wide scope only to explicitly approved rows backed by the audit. Rocky 10.2 fresh-install evidence covers Java, MariaDB, Nginx, Node.js, and PostgreSQL. AlmaLinux 10.3 Python evidence is plan `c0c357ab-2766-48cb-b8ba-ae16c049805c`. |
| PHP 8.2/8.4 EL10 | Rocky 10.2 passed. Narrow to that release or supply evidence for the broader variant. |

Preserve the draft fallback for untested versions. Test matching on supported
and neighboring releases and confirm that draft installs remain lab-only.

## Proposed follow-ups

1. **Saved run report.** Keep immediate temporary-key cleanup. Render a
   read-only local summary for the authorized owner after access ends, with
   zero SSH.
2. **aaPanel handoff.** Publish the verified vendor-selected HTTPS port,
   `/aapanel`, and username. Use the Secret Share ciphertext protocol for
   an owner-only reveal link with 10 reveals and a 24-hour expiry. Keep the
   password and reveal link out of logs and audits. Preserve the root-only
   target password file as fallback. Port 8083 and `bt 8` are out of scope.
3. **Rocky Caddy.** Confirm availability and the pinned signing-key
   fingerprint for the official EL10 repository before editing the definition.
   Retest on Rocky and AlmaLinux, or withdraw the unusable variant.
4. **Ubuntu OpenLiteSpeed.** Confirm the canonical systemd unit and update
   only the affected Ubuntu variants. Retest 22.04, 24.04, and 26.04.
   Keep Debian separately scoped.

### Ubuntu 24.04 aaPanel

Promoted on 2026-12-01 (panel hold closure): Ubuntu 24.04 selects the
supported exact `ubuntu2404-vendor-installer`, next to AlmaLinux 10.3.
Ubuntu 22.04/26.04, Debian 12/13 and other EL releases (including Rocky
10.2) keep the draft fallbacks: lab only, stripped from releases. The plan
carries the Ubuntu 24.04 host-change disclosure, accepted by typing
`aapanel-host-changes`. A live Apply still needs approval for the named
target and its reviewed plan.

## Verified beta results

**26 cases:** 19 install-and-service passes, 4 failures, 3 verification-only
skips. aaPanel's operator handoff failed separately from its install.

Installs were planned, approved, and applied in the visible DSSA pilot. Host checks were independent SSH observations. PASS refers to install and target verification. A successful temporary Apply closes the connection and can prevent a separate Web UI Report. The saved per-component result was read from the controller for those installs.

| OS | Component | Status | Run | Install or verification | Independent check | Web UI handoff |
|---|---|---|---|---|---|---|
| AlmaLinux 10.3 | aaPanel | PASS | A | Installed, verified; exit 0 | Listening and loopback HTTPS marker; SELinux Permissive; firewalld running and panel port allowed | FAIL: URL withheld at vendor-selected port; Report unavailable after connection ended; panel login not attempted |
| Rocky 10.2 | MariaDB | PASS | R | Installed, verified | Service active; mariadb-admin ping passed | Report passed |
| Rocky 10.2 | PostgreSQL | PASS | R | Installed, verified | Service active; pg_isready accepting connections | Report passed |
| Rocky 10.2 | Java | PASS | R | Installed, verified | OpenJDK 21.0.13.1 | Report passed |
| Rocky 10.2 | Node.js | PASS | R | Installed, verified | Node 22.23.4; npm 10.9.9 | Report passed |
| Rocky 10.2 | PHP 8.2 | PASS | R | Installed, verified | php82-php-fpm active | Report passed |
| Rocky 10.2 | PHP 8.4 | PASS | R | Installed, verified | php84-php-fpm active | Report passed |
| Rocky 10.2 | Caddy | FAIL | R | Rolled back: dnf found no matching Caddy package | No working endpoint established | Partial plan and Report showed rollback |
| Rocky 10.2 | Chrony | SKIP | R | Already present; verified | chronyd active | Report passed; fresh install pending |
| Rocky 10.2 | Swap | SKIP | R | Already active; verified | /dev/dm-1 active | Report passed; fresh install pending |
| Rocky 10.2 | Nginx | PASS | N | Installed, verified; exit 0 | Service active; HTTP 200 | Successful job; removed before OpenLiteSpeed |
| Rocky 10.2 | OpenLiteSpeed | PASS | L | Installed, verified; exit 0 | lshttpd active; loopback HTTP 200 | Completed plan visible; Report unavailable after connection ended |
| Rocky 10.2 | Firewall | SKIP | F | Verification only; exit 0 | Existing firewalld running, ssh service permitted, fresh SSH succeeded | Verification result visible; fresh enable pending |
| Ubuntu 24.04 | MongoDB | PASS | U24 | Installed, verified; exit 0 | mongod active; database ping returned 1 | Completed plan visible; Report unavailable after connection ended |
| Ubuntu 24.04 | MySQL | PASS | U24 | Installed, verified; exit 0 | mysql active, local listener on 3306 responds; authenticated ping not tested | Completed plan visible; Report unavailable after connection ended |
| Ubuntu 24.04 | Caddy | PASS | U24 | Installed, verified; exit 0 | Service active; HTTP 200 | Completed plan visible; removed before OpenLiteSpeed |
| Ubuntu 24.04 | PHP 8.3 | PASS | U24 | Installed, verified; exit 0 | php8.3-fpm active | Completed plan visible; Report unavailable after connection ended |
| Ubuntu 24.04 | OpenLiteSpeed | FAIL | L24 | Rolled back: systemd refused to enable linked lsws.service | No HTTP response on loopback 8088 | Report exit 0 and recorded rollback |
| Ubuntu 22.04 | Caddy | PASS | U22 | Installed, verified; exit 0 | Service active; HTTP 200 | Completed plan visible; removed before OpenLiteSpeed |
| Ubuntu 22.04 | PHP 8.2 | PASS | U22 | Installed, verified; exit 0 | php8.2-fpm active | Completed plan visible; Report unavailable after connection ended |
| Ubuntu 22.04 | PHP 8.4 | PASS | U22 | Installed, verified; exit 0 | php8.4-fpm active | Completed plan visible; Report unavailable after connection ended |
| Ubuntu 22.04 | OpenLiteSpeed | FAIL | L22 | Rolled back: systemd refused to enable linked lsws.service | No HTTP response on loopback 8088 | Report exit 0 and recorded rollback |
| Ubuntu 26.04 | OpenLiteSpeed | FAIL | L26 | Rolled back: systemd refused to enable linked lsws.service | No HTTP response on loopback 8088 | Report exit 0 and recorded rollback |
| Debian 13 | Caddy | PASS | D | Installed, verified; exit 0 | Service active; HTTP 200 | Completed job after clock correction |
| Debian 13 | PHP 8.3 | PASS | D | Installed, verified; exit 0 | php8.3-fpm active | Completed job after clock correction |
| Debian 13 | PHP 8.4 | PASS | D | Installed, verified; exit 0 | php8.4-fpm active | Completed job after clock correction |

| Run | Plan UUID | Apply job | Report job if run |
|---|---|---|---|
| A | cfd89452-12a3-4d47-9545-365c572b13e2 | 320848d4a2d7e737 | |
| R | fdcfadb8-c4fe-4e46-abda-4e319848dbb3 | 4bbd16fa302b0ea1 | 2eb42a13044e61a9 |
| N | 92980107-0873-4720-9249-35b35fd87514 | 6a2fea615e3bc3d0 | |
| L | d496575a-f0f0-42b5-a5dc-1db3245d7a3b | 2bcb33c54deb6446 | |
| F | 09faf5d7-d19c-4d66-9934-4985fef9e479 | a0ffe735c62c8064 | |
| U24 | 5b0b49d6-f64c-4acd-ac3f-539fc708aa2b | 5e6a2966b446fee9 | |
| U22 | 7796c870-84f8-4fbf-83b2-52c424a3b640 | 331d65098075001f | |
| L24 | 9cf202be-dcd4-4eac-a0db-934987e90bc9 | f6a31172c0322f18 | c6016aa7b6ded5bf |
| L22 | 525f8ca0-4c5a-4a35-9ed3-9e8cbfc8f6c4 | 722c23c1ae6fe10a | 87b4a563289c721a |
| L26 | 69549a15-c94e-48c2-9615-85c39f52cbd1 | 7bc14e6b4f53ad4f | aeccacd49418440d |
| D | bd5f7aec-f9c0-46ef-a741-4137d37cf405 | 971d32e855b682fb | |

The first Rocky Apply was refused by a pre-existing DirectAdmin transaction. The VM was recovered using its existing dssa-complete-base snapshot. No new snapshot was created. Debian 13 and Ubuntu 26.04 initially refused planning due to clock drift; the guest clocks were corrected and plans were remade. On AlmaLinux the plan displayed the SELinux and firewall effects and both required acknowledgements. The stored root password file was mode 0600 and its contents were not collected. No production Apply or support-flag changes took place.
