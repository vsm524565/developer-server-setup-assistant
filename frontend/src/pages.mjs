// Screens ported from the Python pages (0.5.0 step 2-3). The markup matches
// bridge/webui so the shared style.css and app.js keep working unchanged.

import { html, raw } from "./html.mjs";

const MIN_PASSWORD = 12;

export function csrfField(me) {
  return html`<input type="hidden" name="csrf" value="${me.csrf}">`;
}

export function layout(title, body, me, version) {
  let nav = "";
  if (me && me.must_change) {
    // Forced change: only the way out (UI outline, screen 2).
    nav = html`<nav aria-label="Workspace"><span class="user">${me.user}</span><form method="post" action="/logout" class="inline">${csrfField(me)}<button>Log out</button></form></nav>`;
  } else if (me) {
    nav = html`<nav aria-label="Workspace"><a href="/">Workspace</a> <a href="/servers">Saved servers</a> <a href="/servers/add">Add server</a> <a href="/jobs">Runs</a> <span class="user">${me.user}</span> <a href="/account/password">Change password</a><form method="post" action="/logout" class="inline">${csrfField(me)}<button>Log out</button></form></nav>`;
  }
  return html`<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>${title} · DSSA</title><link rel="stylesheet" href="/static/style.css"><script src="/static/app.js" defer></script></head><body>${nav}<main><h1>${title}</h1>${body}</main><footer class="hint">DSSA ${version}</footer></body></html>`;
}

export function loginPage(version, error) {
  const alert = error ? html`<p class="error" role="alert">${error}</p>` : "";
  return layout("Log in", html`${alert}<form method="post" action="/login"><label>User <input name="user" autocomplete="username" required></label><label>Password <input type="password" name="password" autocomplete="current-password" required></label><button>Log in</button></form>`, null, version);
}

export function passwordPage(me, version, error) {
  const note = me.must_change
    ? html`<p class="warn" role="status">Choose your own password before you continue. The one you were given works only for this first sign-in.</p>`
    : "";
  const alert = error ? html`<p class="error" role="alert">${error}</p>` : "";
  const body = html`${note}${alert}<form method="post" action="/account/password">${csrfField(me)}<label>Current password <input type="password" name="current" autocomplete="current-password" required></label><label>New password (at least ${MIN_PASSWORD} characters) <input type="password" name="new" autocomplete="new-password" minlength="${MIN_PASSWORD}" required></label><label>New password again <input type="password" name="again" autocomplete="new-password" minlength="${MIN_PASSWORD}" required></label><button>Change password</button></form><p class="hint">Changing it signs you out everywhere else. Adding or removing users is done on the DSSA controller's command line.</p>`;
  return layout("Change password", body, me, version);
}

export function serversPage(me, version, servers, testing) {
  if (!servers.length) {
    return layout("Saved servers", html`<p>No saved servers yet.</p><p><a class="button" href="/servers/add">Add server</a></p>`, me, version);
  }
  const rows = servers.map((t) => html`<tr><td><a href="/servers/${encodeURIComponent(t.target_id)}">${t.target_id}</a></td><td><code>${t.host}</code></td>${testing ? html`<td>${t.lab ? "lab" : ""}</td>` : ""}<td><a href="/servers/${encodeURIComponent(t.target_id)}/apps" aria-label="Applications on ${t.target_id}">Applications &rarr;</a></td><td><a href="/servers/${encodeURIComponent(t.target_id)}/remove" aria-label="Remove ${t.target_id}">Remove</a></td></tr>`);
  const kind = testing ? html`<th scope="col">Kind</th>` : "";
  const body = html`<p class="hint">Choose a server to browse its applications.</p><table><caption class="visually-hidden">Saved servers</caption><tr><th scope="col">Server</th><th scope="col">Host</th>${kind}<th scope="col">Open</th><th scope="col"><span class="visually-hidden">Remove</span></th></tr>${rows}</table><p class="hint"><a href="/batch">Batch plan</a> (several servers or applications) stays available from the earlier screen.</p>`;
  return layout("Saved servers", body, me, version);
}

// Removing a saved server: typed-name confirmation (the bridge decides).
export function removeServerPage(me, version, target, error) {
  const alert = error ? html`<p class="error" role="alert">${error}</p>` : "";
  const body = html`${alert}<p>DSSA forgets <b>${target}</b>: it leaves Saved servers and DSSA no longer trusts its host key, so nothing can be planned or run on it. Its plans and reports stay readable. Nothing changes on the server itself: DSSA's SSH key stays authorized there; remove that key on the server if it is still in use.</p><form method="post" action="/servers/${target}/remove">${csrfField(me)}<label>Type <b>${target}</b> to confirm <input name="confirm" autocomplete="off" required></label><button>Remove server</button></form><p><a href="/servers">&larr; Saved servers</a></p>`;
  return layout(`Remove ${target}`, body, me, version);
}

export function serverPage(me, version, server) {
  const rows = server.components.map((c) => html`<tr><td>${c.id}</td><td>${c.how}</td><td>${c.recorded_at}</td><td>${c.packages.map((p) => `${p.package} ${p.version}`).join(", ")}</td></tr>`);
  const empty = html`<tr><td colspan=4>Nothing recorded yet.</td></tr>`;
  const body = html`<p><a href="/servers/${encodeURIComponent(server.target_id)}/apps">Applications on ${server.target_id} &rarr;</a></p><h2>Installed by DSSA</h2><table><tr><th>Component</th><th>How</th><th>When</th><th>Packages</th></tr>${rows.length ? rows : empty}</table>`;
  return layout(server.target_id, body, me, version);
}

export function runsPage(me, version, jobs) {
  const rows = jobs.map((j) => html`<tr><td><a href="/jobs/${encodeURIComponent(j.id)}">${j.id}</a></td><td>${j.kind}</td><td>${j.target}</td><td>${j.user}</td><td>${j.code === null ? "running" : j.code}</td></tr>`);
  return layout("Runs", html`<table><tr><th>Run</th><th>Kind</th><th>Server</th><th>By</th><th>Exit</th></tr>${rows}</table>`, me, version);
}

export function errorPage(me, version, title, message, back = "/") {
  return layout(title, html`<p class="error" role="alert">${message}</p><p><a href="${back}">Back</a></p>`, me, version);
}

export { raw };
