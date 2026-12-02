// Node-native saved reports. The bridge owns authorization, validation and recovery eligibility.
import { html, raw, text } from './html.mjs';
import { csrfField, layout } from './pages.mjs';
import { planPage } from './plans.mjs';

function recovery(me, id, share, label) {
  if (!share.connections.length) return html`<p class="hint">To make a new link, connect to this server again (Add server; "this setup only" is enough). Your connection is offered here once its host key is the one this panel was installed on.</p>`;
  return html`<form method="post" action="/plans/${id}/share" class="inline">${csrfField(me)}<label>Through <select name="connection" required>${share.connections.map(c=>html`<option value="${c.id}">${c.label}</option>`)}</select></label> <button>${label}</button></form><p class="hint">DSSA reads the stored password on the server again and makes a new link with the same limits. It does not change the panel password.</p>`;
}
function shareBody(me, id, panel) {
  const fallback=html`The password is also stored root-only in <code>${panel.password_file}</code> on the server.`;
  const s=panel.share;
  if(!s) return html`<p>${fallback}</p>`;
  if(s.state==='ready' && s.link && s.expires) return html`<div class="secret-share"><p><b>Password link</b> (Secret Share, only for you): <input readonly value="${s.link}" aria-label="Secret Share password link"></p><dl class="meta"><div><dt>Expires</dt><dd>${s.expires}</dd></div><div><dt>Reveal limit</dt><dd>${s.reveal_limit} reveals</dd></div></dl><p>Anyone with this link can read the password until it expires or its reveals are used, so share it only with the person who needs it.</p><p>${fallback}</p>${recovery(me,id,s,'The link no longer opens? Make a new password link')}</div>`;
  if(s.state==='pending') return html`<div class="secret-share"><p role="status">The password link is being made; reload this page in a moment.</p><p>${fallback}</p></div>`;
  const why=s.state==='expired' ? `The password link expired${s.expires ? ' on '+s.expires : ''}.` : s.reason;
  return html`<div class="secret-share"><p class="warn" role="status">${why}</p><p>${fallback}</p>${recovery(me,id,s,'Make a new password link')}</div>`;
}
// A panel installed without a published login: the install's owner can set its access up now.
function setupBody(me, id, p) {
  const intro = html`<p class="warn" role="status">The login for this panel was not set up when it was installed, so there is no URL, username or password link yet.</p>`;
  if (!p.owner) return html`<div class="panel-access"><h3>${p.title}</h3>${intro}<p class="hint">Only the user who installed it can set up its access.</p></div>`;
  if (!p.connections.length) return html`<div class="panel-access"><h3>${p.title}</h3>${intro}<p class="hint">To set it up, connect to this server again (Add server; "this setup only" is enough). Your connection is offered here once its host key is the one this panel was installed on.</p></div>`;
  return html`<div class="panel-access"><h3>${p.title}</h3>${intro}<form method="post" action="/plans/${id}/access" class="inline">${csrfField(me)}<label>Through <select name="connection" required>${p.connections.map(c=>html`<option value="${c.id}">${c.label}</option>`)}</select></label> <button>Set up panel access</button></form><p class="hint">DSSA sets the panel's login with the panel's own tool, checks it, then shows the URL, username and an owner-only password link here. The password the installer chose stops working.</p></div>`;
}
export function reportBody(me,v) {
  const r=v.report;
  if(!r) return html``;
  let body;
  if(r.state==='missing') body=html`<p>No saved run report for this plan on this machine.</p>`;
  else if(r.state!=='ready') body=html`<p class="warn">The saved run report could not be read.</p>`;
  else {
    const table=r.rows.length ? html`<table><tr><th>Component</th><th>Outcome</th></tr>${r.rows.map(x=>html`<tr><td>${x.component}</td><td>${x.outcome}</td></tr>`)}</table>` : html`<p>No component results were saved.</p>`;
    const panels=r.panels.map(p=>html`<div class="panel-access"><h3>${p.title}</h3><dl class="meta"><div><dt>URL</dt><dd><code>${p.url}</code></dd></div><div><dt>Username</dt><dd><code>${p.username}</code></dd></div></dl><p>Verified on the server after install (${p.checked}).${p.missing_host ? ' Replace SERVER-ADDRESS with the address you connected to.' : ''} The password itself is never shown on this page.</p>${shareBody(me,v.plan_id,p)}</div>`);
    const setup=(r.setup||[]).map(p=>setupBody(me,v.plan_id,p));
    body=html`<p>Status <b>${r.status}</b>${r.finished_at ? ' · finished '+r.finished_at : ''}. Read from this machine; the server was not contacted.</p>${table}${panels}${setup}`;
  }
  return html`<section class="saved-report"><h2>Saved run report</h2>${body}</section>`;
}
function summary(v) {
  const rows=v.steps.map(s=>html`<tr class="a-${s.action.toLowerCase()}"><td>${s.component}</td><td>${s.action}</td><td>${s.variant||'-'}</td><td><ul>${s.reasons.map(r=>html`<li>${r}</li>`)}</ul></td></tr>`);
  return html`<dl class="meta"><div><dt>Server</dt><dd>${v.target_id}</dd></div><div><dt>Operation</dt><dd>${v.operation}</dd></div><div><dt>Changes</dt><dd>${v.changes.join(', ')||'nothing'}</dd></div>${v.skipped.length?html`<div><dt>Verified only</dt><dd>${v.skipped.join(', ')}</dd></div>`:''}<div><dt>Held or blocked</dt><dd>${v.held.join(', ')||'none'}</dd></div></dl><p>Plan <code>${v.plan_id}</code> on <b>${v.target_id}</b> (${v.package_manager}) · ${v.operation.toUpperCase()}${v.all_or_nothing?' · ALL OR NOTHING':''} · host key <code>${v.host_key}</code> · created ${v.created_at}</p><table><tr><th>Component</th><th>Action</th><th>Variant</th><th>Reasons</th></tr>${rows}</table>`;
}
export function planReportPage(me,version,v) {
  const report=reportBody(me,v);
  if(v.historical && v.removed_server) return layout('Plan',html`${summary(v)}${report}<p class="notice" role="status">The saved server <b>${v.target_id}</b> was removed. You can read this plan and its saved run report here, but it cannot be approved, applied, reported on the server again or resumed. To work on the server, add it again and make a new plan.</p>`,me,version);
  if(v.historical) return layout('Plan',html`${summary(v)}${report}<p class="notice" role="status">This plan was made on an earlier temporary connection to <b>${v.target_id}</b>${v.legacy?' before ownership was recorded':', which has ended'}. You can read it and its saved run report here, but it cannot be approved, applied, reported on the server again or resumed. To work on the server, connect again and make a new plan.</p>`,me,version);
  // Existing native plan renderer owns its controls and layout. Insert our trusted
  // native fragment immediately before the fixed main closing tag.
  return raw(text(planPage(me,version,v)).replace('</main>',text(report)+'</main>'));
}
