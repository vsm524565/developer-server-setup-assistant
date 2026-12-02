# Node.js frontend — implementation and release gates

Status: 2026-12-02 implementation covers all browser screens, including
saved reports, Secret Share recovery and Batch. Node 22 has no npm dependencies.
**HTTPS proxy → Node frontend → Python bridge API (Unix socket) → Bash → SSH.**
Python HTML reference handlers remain in source for regression comparison;
production units use `--api-only` with no Python HTTP listener.
the Node server no longer forwards browser HTML requests to them. Production
cutover and the final deployed-browser acceptance remain owner-gated.

## Goals and rules

- The browser talks only to the Node.js frontend. The frontend runs no system
  commands, holds no SSH keys, plans, approvals or passwords at rest.
- Every rule stays in the bridge: sign-in, sessions, CSRF, ownership, plan
  checks, approval-before-apply, typed names, audit log, Secret Share,
  release mode (no lab or draft data in a release). The frontend only shows
  what the bridge returns and posts what the operator chose.
- No third-party npm packages in the first version: Node 22 built-ins only
  (`node:http`, `node:https`, `node:test`). This avoids a supply chain on a
  controller that holds SSH keys. A framework can be a later, separate decision.

## Bridge JSON API (new `bridge/webui/api.py`, thin layer over `App`)

Listens on a 0660 Unix socket owned by the bridge account and the
`dssa-webui` group. Filesystem permissions authorize the frontend service.
Every call
except login carries the user's session token; every change carries the
session's CSRF token, checked by the bridge as today.

| Area | Calls (all JSON) |
|---|---|
| Account | `POST /api/login`, `POST /api/logout`, `GET /api/me` (user, must_change, version, mode), `POST /api/account/password` |
| Servers | `GET /api/servers`, `POST /api/servers/scan`, `POST /api/servers/enrol`, `POST /api/servers/{t}/end`, `POST /api/servers/{t}/cleanup/retry` |
| Apps | `GET /api/servers/{t}/apps` (catalog, installed state, panel ownership) |
| Plans | `POST /api/servers/{t}/plan`, `POST /api/plan` (one or more targets), `GET /api/plans/{id}` (steps as displayed, plan hash, risky names), `POST /api/plans/{id}/approve`, `/apply`, `/report`, `/resume`, `/share` |
| Runs | `GET /api/jobs`, `GET /api/jobs/{id}`, `GET /api/jobs/{id}/poll?offset=`, `POST /api/jobs/{id}/input`, `POST /api/jobs/{id}/stop` |
| Batches | `GET /api/batch` (form), `GET /api/batches/{id}`, `POST /api/batches/{id}/approve`, `/apply` |

The forced password change applies to the API exactly as to pages: until it
is done, everything but `/api/me`, `/api/account/password` and logout answers
`403 {"error": "password_change_required"}`.

### Contract adjustments from the UI outline review (2026-12-01)

Source: `dssa-lab-evidence/nodejs-ui-outline/outline.md` (Antigravity).

1. Every `/api/*` answer is JSON: an expired session is `401 {"error":
   "session_expired"}`, never a 303 to `/login` (the run page's poll must
   not loop on "Lost contact").
2. `GET /api/me` returns `must_change`; the frontend shows the minimal nav
   (user + Log out) while it is true.
3. `GET /api/plans/{id}` returns steps **as displayed** (release wording
   `BLOCKED` / "Not available for this OS in this release."), plus `state`
   (`needs_approval`, `approved_by`, `approved_by_other`, `used`,
   `already_run`, `historical`, `release_refused`), `runnable`, `plan_hash`,
   `issues`, and risky confirmations as `[{name, what, warnings}]`. The
   frontend never derives these itself.
4. Workspace: `GET /api/workspace` returns temporary connections and the
   pending-cleanup rows with their fixed status codes (`removing`,
   `pending`, `retiring`, `expired_retiring`, `needs_repair`, …) and the
   one-time flash code; display text stays in the frontend.
5. Add server: `409` answers keep the non-leaking split (owner-specific
   codes only for the owner, one generic code otherwise); scans return
   `{pending, keys}` and never echo the SSH password.
6. Secret Share: authenticated `GET /api/plans/{id}` includes allowlisted
   report access and share fields; password links and recovery choices are
   present only for their recorded owner. Reads never create a link;
   `POST /api/plans/{id}/share` performs owner-authorized renewal.
7. Password change success returns `{"flash": "password_changed"}` so the
   frontend can confirm it; the new session token comes back only in the
   frontend↔bridge response, never in a URL.

## Frontend app (`frontend/`)

```
frontend/
  package.json          name, version (= ../VERSION), "type": "module", no dependencies
  src/server.mjs        loopback HTTP server, security headers, native routing
  src/bridge.mjs        API client: Unix socket, session cookie → token, timeouts
  src/html.mjs          tagged-template HTML with mandatory escaping
  src/*.mjs             account, workspace, server, plan/run, report and batch renderers
  # shared assets remain in bridge/webui/static and are served locally by Node
  test/*.test.mjs       node --test
```

Sessions: the frontend sets the browser cookie (HttpOnly, SameSite=Strict,
Secure) with the bridge's session token and forwards it; it keeps no session
state. TLS terminates at the HTTPS proxy; Node listens on loopback and the API
uses the private Unix socket.

## Migration order (Python pages keep working until each is replaced)

The Node server renders every browser screen from structured bridge data.
Unknown paths return a native 404; Python reference pages are not forwarded.

1. Bridge API: `api.py` + tests for each call (authorisation, CSRF, forced
   change, release mode, ownership). No page changes.
2. Node skeleton + proxy + login/logout/change password.
3. Workspace, saved servers, runs list (read-only screens).
4. Apps catalog + plan creation.
5. Plan, approval (typed names, reviewed box), apply, live run with polling
   and terminal input.
6. Add server / host-key scan / enrol / temporary access end and cleanup retry.
7. Saved run report + Secret Share link display.
8. Default switch after Antigravity's browser E2E passes; then remove the
   Python HTML pages and keep `bridge/webui` as the API only (also ends the
   2,480-line `app.py` problem).

Status (2026-12-02): steps 1–7 and native Batch form/detail/actions are
implemented. Reports are allowlisted structured data, with owner-only links
and explicitly selected recovery connections. Batch ownership, per-plan
hashes, typed approvals, release refusal and sequential execution remain in
the bridge. An owner-only Stop control releases waiting local jobs; it does
not claim remote installers stopped or rollback completed. Run Report before
retrying a stopped remote operation.

The final public switch is pending owner approval and deployed-browser
acceptance. Python reference handler deletion is a separate cleanup after
that acceptance; there is no browser HTML fallback in the Node frontend.

## Tests

- Bridge API: Python `unittest` per call, including refusals.
- Frontend: `node --test` (Node 22 in `~/.local` on the dev machine) for
  escaping, routing, the bridge client against a fake bridge, and each page's
  rendering of success, error and empty states.
- Antigravity → Gemini: browser E2E on the lab controller per step, from the
  UI outline in `dssa-lab-evidence/nodejs-ui-outline/outline.md`.

## Decisions in force

- No npm dependencies; Node 22 built-ins only.
- Unix socket API, mode 0660, group `dssa-webui`.
- Two services: bridge and frontend; TLS terminates at nginx/aaPanel.
- Preserve production state at cutover; never substitute staging state.
- Preserve the prior pilot, nginx configuration and state backup for rollback.
- Staging deployment, production cutover, push and merge require the applicable
  owner approval; local implementation and fixture tests do not authorize them.
