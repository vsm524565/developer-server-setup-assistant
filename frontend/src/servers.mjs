// Add server, host-key confirmation (0.5.0 step 6). Rules and wording are
// the bridge's (bridge/webui/servers_view.py); the markup is the Python
// pages' own, byte for byte. Never shows or keeps a password.

import { html } from "./html.mjs";
import { csrfField, layout } from "./pages.mjs";

// [["text", plain] | ["link", href, label]] from the bridge, escaped here.
export function segmentsHtml(segments) {
  return segments.map((s) => (s[0] === "link" ? html`<a href="${s[1]}">${s[2]}</a>` : html`${s[1]}`));
}

export function addPage(me, version, testing, values = {}, segments = null) {
  const error = segments ? segmentsHtml(segments) : null;
  const invalid = error ? html` aria-invalid="true" aria-describedby="name-error"` : "";
  const banner = error ? html`<p class="notice error" role="alert" id="name-error">${error}</p>` : "";
  const lab = testing
    ? html`<label><input type="checkbox" name="lab" value="1"${values.lab ? html` checked` : ""}> lab server</label>`
    : "";
  const body = html`${banner}<form method="post" action="/servers/scan">${csrfField(me)}<label>Name <input name="name" pattern="[a-z0-9][a-z0-9_-]{0,63}" required value="${values.name}"${invalid}></label><label>Host <input name="host" required value="${values.host}"></label><label>Port <input name="port" type="number" value="${values.port || 22}" min="1" max="65535"></label><label>SSH user <input name="user" required value="${values.user}"></label>${lab}<label><input type="checkbox" name="save" value="1"${values.save ? html` checked` : ""}> Save this server for future use</label><p class="hint">Not saved: DSSA installs a key for this setup only. It stops working after 60 minutes, and DSSA removes it after a successful run, when you sign out or end access. Nothing is added to Saved servers.</p><button>Read its host key</button></form>`;
  return layout("Add a server", body, me, version);
}

export function scanPage(me, version, shown) {
  // Fixed copy, as markup (the Python page does not escape its apostrophe).
  const use = shown.save ? html`used once to install the master's key, then dropped`
    : html`used once to install a key for this setup only, then dropped`;
  const choices = shown.keys.map((k) => html`<label><input type="radio" name="fingerprint" value="${k.fingerprint}" required> ${k.type} <code>${k.fingerprint}</code></label>`);
  const body = html`<p>${shown.host}:${shown.port} offers these host keys. Compare one with the server's own (for example <code>ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub</code> on its console) before you confirm it.</p><form method="post" action="/servers/enrol">${csrfField(me)}<input type="hidden" name="pending" value="${shown.pending}">${choices}<label>Password of <b>${shown.user}</b> (${use}): <input type="password" name="password" autocomplete="off" required></label><button>${shown.save ? "Confirm key and save server" : "Confirm key and connect for this setup"}</button></form>`;
  return layout(`Add ${shown.name}`, body, me, version);
}
