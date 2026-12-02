# Deploying the Node.js frontend (0.5.0)

Layers: **browser → HTTPS proxy (nginx/aaPanel, your domain) → Node.js
frontend (loopback) → Python bridge (Unix socket API only) →
Bash backend → servers over SSH.** Design: `docs/design/nodejs-frontend.md`.

## Pieces

| Piece | Runs as | Listens | Template |
|---|---|---|---|
| Python bridge | `dssa-webui` | `/run/dssa-bridge/bridge.sock` (API, 0660; `--api-only`) | `deploy/systemd/dssa-bridge.service` |
| Node.js frontend | `dssa-frontend` (in group `dssa-webui`) | `127.0.0.1:18446` | `deploy/systemd/dssa-frontend.service` |
| HTTPS proxy | nginx | your domain, 443 | `deploy/nginx/dssa-frontend.conf` |

- Node.js 22 from nodejs.org (checksum verified), unpacked under
  `/opt/dssa-node/`; `current` points at the version in use. No npm packages.
- The frontend has no state or secrets; the bridge keeps sessions, plans,
  approvals, the audit log and the SSH key under `/var/lib/dssa-webui`.
- Release mode is the default (no lab or draft UI). `--testing` on the bridge
  is for lab use only.
- Node renders all browser screens, including completed/historical reports,
  owner-only Secret Share recovery and Batch. Every response carries
  `X-DSSA-Served-By: frontend`. Production bridge units use `--api-only`: no Python HTTP listener.
  Reference handlers remain in source for regression comparison only.
- `DSSA_PAGES_URL` is an optional legacy setting, not a frontend dependency.

## Install

1. `bash docs/webui/package-release.sh REVISION OUTDIR`; copy the archive,
   check its SHA-256, extract to `/opt/dssa-releases/<name>`. Normalize the
   extracted tree to `root:root` and remove group/other write permissions
   before starting services. Tar extraction can preserve the builder's UID
   and group-write bits, which the definition loader correctly refuses.
2. Create the `dssa-frontend` system user; add it to group `dssa-webui`.
3. Install the two units (set `WorkingDirectory` to the release), then
   `systemctl enable --now dssa-bridge dssa-frontend`.
4. Add the nginx site for your domain; check `nginx -t`; reload.
5. Create users on the command line: `python3 -m bridge.webui adduser NAME`
   (as `dssa-webui`, in the release folder); they choose a password at
   first sign-in.

## Upgrade and roll back

Extract the new release next to the old one, back up `/var/lib/dssa-webui`,
point both units' `WorkingDirectory` at the new folder, restart both. To roll
back, point them at the previous folder and restart. Restarting signs
everyone out and ends temporary connections; do it while no run is active.

## Cutover acceptance

Use production state (`/var/lib/dssa-webui/.config/dssa-webui` on the lab
pilot), not staging's separate users and inventory. With no active runs,
back up state, service units and nginx configuration. Test nginx before
switching the public endpoint to the loopback Node listener. Verify login,
password self-service, inventory, report/link ownership, Batch and internal
port isolation. Keep the previous pilot release and proxy target for rollback;
define the state restore boundary before permitting new production writes.
Do not delete the Python reference handlers until deployed-browser acceptance.

## Controller deployment record (2026-12-02)

Checkpoint `7828d7c` (0.5.0) serves production HTTPS :8443 through
`dssa-frontend` on `127.0.0.1:18449` and the socket-only `dssa-bridge`.
The template's port 18446 remains assigned to isolated staging :8444.
Production uses `/var/lib/dssa-webui`; staging uses
`/var/lib/dssa-webui-next`. Their accounts are managed separately.
Both ports currently share the host's `dssa_session` cookie: signing into
one replaces the other instance's browser session, without changing either
account's password. Use separate hostnames when simultaneous access is needed.
Production's 0.4.0 `dssa-webui-pilot` is stopped/disabled, retained for rollback.

Backup: `/var/backups/dssa-webui-pilot/pre-7828d7ccddfe-20261202T060334Z`.
Evidence and rollback instructions:
`/home/vivek/dssa-lab-evidence/production-cutover-20261202/`.
The 17/17 HTTPS acceptance checks and owner sign-in passed. Internal TCP
listeners are unreachable from the workstation and the bridge socket denies
users outside its group. Existing users/inventory were preserved at cutover;
the owner later authorized a password reset and completed first-sign-in change.
Do not automatically restore old state over writes made after cutover.
