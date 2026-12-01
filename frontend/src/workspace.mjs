// Workspace and Applications screens (0.5.0 steps 3-4). The markup is the
// Python pages' own (bridge/webui/app.py), so style.css and app.js work
// unchanged; a parity test compares the two byte for byte. Wording that
// depends on state (flashes, cleanup states) comes from the bridge as text.

import { html } from "./html.mjs";
import { csrfField, layout } from "./pages.mjs";

function flashHtml(flash) {
  return flash ? html`<p class="${flash.css}" role="${flash.role}" id="flash">${flash.text}</p>` : "";
}

function pendingHtml(pending, me) {
  if (!pending.length) return "";
  const rows = pending.map((p) => {
    const action = p.retry
      ? html`<form method="post" action="/servers/${p.target_id}/cleanup/retry" class="inline">${csrfField(me)}<input type="hidden" name="connection" value="${p.tag}"><button aria-label="Retry cleanup for ${p.target_id}"${p.disabled ? html` disabled` : ""}>Retry cleanup</button></form>`
      : "";
    return html`<tr><td><strong>${p.target_id}</strong></td><td><code>${p.host}</code></td><td><span class="chip ${p.tone}">${p.chip}</span><span class="desc">${p.text}</span></td><td>${p.expiry}</td><td>${action}</td></tr>`;
  });
  return html`<section aria-labelledby="pending-cleanup-heading" class="card"><h2 id="pending-cleanup-heading">Pending access cleanup</h2><p class="hint">These temporary connections are no longer active. Remote keys stop working at their expiry time, while each server name stays reserved until local retirement completes. Only you can see your entries.</p><table><caption class="visually-hidden">Temporary server names awaiting access cleanup</caption><thead><tr><th scope="col">Server</th><th scope="col">Host</th><th scope="col">Status</th><th scope="col">Key expiry</th><th scope="col">Action</th></tr></thead><tbody>${rows}</tbody></table></section>`;
}

export function workspacePage(me, version, ws) {
  let body = html`${flashHtml(ws.flash)}<p class="hint">Resume with a saved server or connect a new one.</p><div class="options"><a class="card option" href="/servers"><strong>Saved servers</strong><span class="hint">Choose from your inventory and open its applications.</span></a><a class="card option" href="/servers/add"><strong>Add server</strong><span class="hint">Check a new server's host key, then save it or use it for this setup only.</span></a></div>`;
  if (ws.temporary.length) {
    const rows = ws.temporary.map((m) => html`<tr><td>${m.target_id}</td><td><code>${m.host}</code></td><td>${m.expires}</td><td><a href="/servers/${m.target_id}/apps">Applications &rarr;</a></td><td><form method="post" action="/servers/${m.target_id}/end" class="inline">${csrfField(me)}<input type="hidden" name="connection" value="${m.tag}"><button>End access</button></form></td></tr>`);
    body = html`${body}<h2>This setup only</h2><p class="hint">Servers you connected without saving. Only you see them.</p><table><tr><th scope="col">Server</th><th scope="col">Host</th><th scope="col">Access ends</th><th scope="col">Open</th><th scope="col"></th></tr>${rows}</table>`;
  }
  return layout("Workspace", html`${body}${pendingHtml(ws.pending, me)}`, me, version);
}

// --- Applications ---------------------------------------------------------------

const searchText = (a) => [a.id, a.name, a.label, a.description].join(" ").toLowerCase();
const last = (query, key) => query.getAll(key).filter((v) => v !== "").at(-1) ?? "";
const NEEDS = { install: "0", adopt: "0", update: "1", remove: "1" };
const HINTS = { install: "not installed", adopt: "installed without DSSA", update: "installed", remove: "installed by DSSA" };

// The query as the Python page reads it: search, category, chosen row and the
// selection (sel=…), which lives in the URL so it survives without JavaScript.
export function appsQuery(view, query) {
  const byId = Object.fromEntries(view.catalog.map((a) => [a.id, a]));
  const search = Array.from(last(query, "q").trim()).slice(0, 64).join("");
  let category = last(query, "category");
  if (!Object.hasOwn(view.categories, category)) category = "";
  const selected = [...new Set(query.getAll("sel"))].filter((c) => Object.hasOwn(byId, c)).slice(0, view.max_selected);
  return { byId, search, category, chosen: last(query, "app"), selected };
}

function details(app, selected, managed) {
  if (!app) return "";
  let notes = "";
  if (Object.hasOwn(managed, app.id)) {
    notes = html`<p class="notice">Managed by ${managed[app.id]}: use the panel's own tools. The planner holds this for review on a panel server.</p>`;
  }
  if (app.draft) notes = html`${notes}<p class="warn">Draft component: lab servers only.</p>`;
  const where = selected.includes(app.id) ? "In your selection." : "Tick its box in the list to add it to your selection.";
  return html`<h2 id="selected-app" tabindex="-1">${app.name}</h2><p class="hint">${app.label} · <code>${app.id}</code></p>${app.description ? html`<p>${app.description}</p>` : ""}${notes}<p class="hint" id="chosen-hint" data-id="${app.id}">${where}</p><hr>`;
}

function selection(me, view, byId, selected, kept) {
  const names = selected.map((c) => html`<li>${byId[c].name}</li>`);
  const installed = view.record_known ? new Set(selected.map((c) => Object.hasOwn(view.recorded, c))) : new Set();
  const mixed = installed.size > 1;
  const fallback = installed.size === 1 && installed.has(true) ? "update" : "install";
  const radios = view.operations.map((op) => html`<label><input type="radio" name="operation" value="${op.id}" data-needs="${NEEDS[op.id]}" required${op.id === fallback ? html` checked` : ""}> ${op.label} <span class="hint">(${HINTS[op.id]})</span></label>`);
  const drafts = selected.some((c) => byId[c].draft);
  const draft = !view.testing
    ? html`<div id="draft-choice" hidden></div>`
    : html`<div id="draft-choice"${drafts ? "" : html` hidden`}>${view.lab
      ? html`<label><input type="checkbox" name="allow_draft" value="1"> allow the drafts in this selection (you type each draft's name again at approval)</label>`
      : html`<p class="hint">Drafts run on lab servers only; on this server the planner holds them.</p>`}</div>`;
  const t = view.target_id;
  return html`<form method="post" action="/servers/${t}/plan" id="plan-form">${csrfField(me)}<h2>Selected (<span id="sel-count" tabindex="-1">${selected.length}</span>)</h2><ul id="sel-list">${names}</ul>${kept}<p class="hint" id="sel-empty"${selected.length ? html` hidden` : ""}>Tick one or more applications in the list. They go into one plan, with one approval.</p><p><a href="/servers/${t}/apps" id="sel-clear"${selected.length ? "" : html` hidden`}>Clear selection</a></p><fieldset><legend>Action for all selected</legend>${radios}</fieldset><p class="warn" id="sel-mixed"${mixed ? "" : html` hidden`}>Your selection mixes installed and not installed applications. One plan has one action: split them into two plans.</p>${draft}<button id="plan-button">Review plan</button><p class="hint">Planning reads the server and changes nothing. Approval and Apply are separate steps.</p></form>`;
}

export function appsPage(me, version, view, query) {
  const { byId, search, category, chosen, selected } = appsQuery(view, query);
  const t = view.target_id;
  const needle = search.toLowerCase();
  const shown = view.catalog.filter((a) => (!category || a.category === category) && (!needle || searchText(a).includes(needle)));

  const link = (id) => {
    const params = new URLSearchParams([["app", id]]);
    if (search) params.append("q", search);
    if (category) params.append("category", category);
    for (const c of selected) params.append("sel", c);
    return `/servers/${t}/apps?${params}`;
  };
  const tags = (a) => {
    let out = "";
    if (Object.hasOwn(view.recorded, a.id)) {
      out = view.recorded[a.id] === "adopted"
        ? html`<span class="chip ok">Installed (adopted)</span>` : html`<span class="chip ok">Installed</span>`;
    }
    if (Object.hasOwn(view.managed, a.id)) out = html`${out}<span class="chip warn">Managed by ${view.managed[a.id]}</span>`;
    if (a.draft) out = html`${out}<span class="chip warn">Draft</span>`;
    return out;
  };
  const stateAttrs = (a) => {
    const installed = !view.record_known ? "" : (Object.hasOwn(view.recorded, a.id) ? "1" : "0");
    return html`data-id="${a.id}" data-name="${a.name}" data-installed="${installed}" data-draft="${a.draft ? "1" : "0"}"`;
  };

  const rows = shown.map((a) => html`<li><input type="checkbox" class="pick" form="plan-form" name="component" value="${a.id}" ${stateAttrs(a)} aria-label="Select ${a.name}"${selected.includes(a.id) ? html` checked` : ""}><a class="app-row" href="${link(a.id)}" data-search="${searchText(a)}" data-category="${a.category}"${a.id === chosen ? html` aria-current="true"` : ""}><span><strong>${a.name}</strong> <span class="hint">· ${a.label}</span>${a.description ? html`<span class="desc">${a.description}</span>` : ""}</span><span class="tags">${tags(a)}</span></a></li>`);
  const options = Object.entries(view.categories)
    .sort((x, y) => (x[1] < y[1] ? -1 : x[1] > y[1] ? 1 : 0))
    .map(([k, v]) => html`<option value="${k}"${k === category ? html` selected` : ""}>${v}</option>`);
  const state = view.record_known
    ? html`<p class="hint">Installed state: from DSSA's install record on the server. A control panel installed without DSSA is found when you plan.</p>`
    : html`<p class="warn" role="status">Installed state unavailable: ${String(view.unavailable || "").replace(/\.+$/, "")}. Every action is offered; the planner checks the server.</p>`;
  const filters = html`<form method="get" action="/servers/${t}/apps" class="filters" role="search" id="filters"><label>Search <input type="search" name="q" value="${search}" id="app-search" autocomplete="off"></label><label>Category <select name="category" id="app-category"><option value="">All categories</option>${options}</select></label>${chosen ? html`<input type="hidden" name="app" value="${chosen}">` : ""}${selected.map((c) => html`<input type="hidden" name="sel" value="${c}" class="keep-sel">`)}<button>Filter</button></form>`;
  const listing = rows.length
    ? html`<ul class="catalog" id="app-list" aria-label="Applications">${rows}</ul>`
    : html`<p class="hint" id="app-empty">No matching applications.</p>`;
  // Selected applications the filter hides still belong to the plan.
  const shownIds = new Set(shown.map((a) => a.id));
  const kept = selected.filter((c) => !shownIds.has(c))
    .map((c) => html`<input type="hidden" class="pick" name="component" value="${c}" ${stateAttrs(byId[c])}>`);
  const temp = view.temporary;
  const where = temp ? ` · This setup only, access ends ${temp.expires}` : " · Saved server";
  const side = html`${details(byId[chosen], selected, view.managed)}${selection(me, view, byId, selected, kept)}`;
  const body = html`<p><a href="${temp ? "/" : "/servers"}">&larr; ${temp ? "Workspace" : "Saved servers"}</a></p><p>${t} · <code>${view.host}</code>${view.lab ? " · lab" : ""}${where}</p>${state}<div class="grid"><section class="card">${filters}${listing}</section><section class="card" aria-live="polite">${side}</section></div>`;
  return layout("Applications", body, me, version);
}

// The Python pages' "Not done" page: the message, the planner's issues, Back.
export function notDonePage(me, version, message, issues = [], back = "/") {
  const items = issues.map((i) => html`<li>${i}</li>`);
  return layout("Not done", html`<p class="error" role="alert">${message}</p><ul>${items}</ul><p><a href="${back}">Back</a></p>`, me, version);
}
