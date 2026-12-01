# Deploying the Node.js frontend (0.5.0)

Layers: **browser → HTTPS proxy (nginx/aaPanel, your domain) → Node.js
frontend (loopback) → Python bridge (Unix socket API + loopback pages) →
Bash backend → servers over SSH.** Design: `docs/design/nodejs-frontend.md`.

## Pieces

| Piece | Runs as | Listens | Template |
|---|---|---|---|
| Python bridge | `dssa-webui` | `127.0.0.1:18445` (pages), `/run/dssa-bridge/bridge.sock` (API, 0660) | `deploy/systemd/dssa-bridge.service` |
| Node.js frontend | `dssa-frontend` (in group `dssa-webui`) | `127.0.0.1:18446` | `deploy/systemd/dssa-frontend.service` |
| HTTPS proxy | nginx | your domain, 443 | `deploy/nginx/dssa-frontend.conf` |

- Node.js 22 from nodejs.org (checksum verified), unpacked under
  `/opt/dssa-node/`; `current` points at the version in use. No npm packages.
- The frontend has no state or secrets; the bridge keeps sessions, plans,
  approvals, the audit log and the SSH key under `/var/lib/dssa-webui`.
- Release mode is the default (no lab or draft UI). `--testing` on the bridge
  is for lab use only.
- Screens not yet ported are forwarded by the frontend to the bridge's
  pages with the same session; nothing extra is exposed. Every answer's
  `X-DSSA-Served-By` header says which side served it (`frontend` or
  `pages`). Ported: login/logout, password, Workspace, Saved servers, a
  server's record, Applications and plan creation, the plan page with
  approve/apply/Report/Resume, Runs, the run page with polling and terminal
  input, Add server with host-key scan and enrolment, End access and
  cleanup retry. Still Python: the read-only page of a plan from an ended connection (saved report,
  Secret Share), Batch.

## Install

1. `bash docs/webui/package-release.sh REVISION OUTDIR`; copy the archive,
   check its SHA-256, extract to `/opt/dssa-releases/<name>` (root-owned).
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
