// Plan and Run screens (0.5.0 step 5). The bridge decides what the plan page
// offers (bridge/webui/plan_view.py); this renders the Python pages' markup
// byte for byte, so app.js drives the run terminal unchanged.

import { html } from "./html.mjs";
import { csrfField, layout } from "./pages.mjs";

const REVIEWED_BOX = html`<label class="choice"><input type="checkbox" name="reviewed" value="1" required> I reviewed the target, operation and warnings.</label>`;

function summary(v) {
  const rows = v.steps.map((s) => html`<tr class="a-${s.action.toLowerCase()}"><td>${s.component}</td><td>${s.action}</td><td>${s.variant || "-"}</td><td><ul>${s.reasons.map((r) => html`<li>${r}</li>`)}</ul></td></tr>`);
  const skipped = v.skipped.length ? html`<div><dt>Verified only</dt><dd>${v.skipped.join(", ")}</dd></div>` : "";
  return html`<dl class="meta"><div><dt>Server</dt><dd>${v.target_id}</dd></div><div><dt>Operation</dt><dd>${v.operation}</dd></div><div><dt>Changes</dt><dd>${v.changes.join(", ") || "nothing"}</dd></div>${skipped}<div><dt>Held or blocked</dt><dd>${v.held.join(", ") || "none"}</dd></div></dl><p>Plan <code>${v.plan_id}</code> on <b>${v.target_id}</b> (${v.package_manager}) · ${v.operation.toUpperCase()}${v.all_or_nothing ? " · ALL OR NOTHING" : ""} · host key <code>${v.host_key}</code> · created ${v.created_at}</p><table><tr><th>Component</th><th>Action</th><th>Variant</th><th>Reasons</th></tr>${rows}</table>`;
}

function inlineForm(me, action, label) {
  return html`<form method="post" action="${action}" class="inline">${csrfField(me)}<button>${label}</button></form>`;
}

function controls(me, v) {
  const id = v.plan_id;
  if (v.already_run) {
    const r = v.already_run;
    return html`<p>Already run: status <b>${r.status}</b>${r.outcomes ? html` (${r.outcomes})` : ""}. A plan runs only once; make a new plan to run again.</p>${inlineForm(me, `/plans/${id}/report`, "Report")}`;
  }
  let body = "";
  if (v.nothing_runnable) {
    body = html`<p class="notice" role="status">Nothing in this plan can run on <b>${v.target_id}</b>: the planner held or blocked every step. Its reasons are in the table above.</p>`;
  }
  if (v.issues.length) body = html`${body}<ul class='error'>${v.issues.map((i) => html`<li>${i}</li>`)}</ul>`;
  if (v.release_refused) return body;
  const by = v.approved_by;
  if (v.control === "verify") {
    body = html`${body}<form method="post" action="/plans/${id}/apply">${csrfField(me)}<p>Verification only: no approval needed.</p><button>Run verification</button></form>`;
  } else if (v.control === "approve") {
    const fields = v.confirm.map((c) => html`${c.warnings.map((w) => html`<p class="warn">${w}</p>`)}<label>Type <b>${c.name}</b> to ${c.what}: <input name="name_${c.name}" autocomplete="off" required></label>`);
    body = html`${body}<form method="post" action="/plans/${id}/approve">${csrfField(me)}<p>Approving runs exactly: <b>${v.runnable.join(", ")}</b> (single use, 30 minutes from planning). Only you can apply it.</p>${fields}${REVIEWED_BOX}<button>Approve plan</button></form>`;
  } else if (v.control === "approved_other") {
    body = html`${body}<p class="notice">Approved by <b>${by}</b>; only ${by} can apply it.</p>`;
  } else if (v.control === "apply") {
    body = html`${body}<form method="post" action="/plans/${id}/apply">${csrfField(me)}<p>Approved by ${by || "you"}. Apply is a separate step: it logs in first; sudo will ask on the server, in the run page.</p><button>Apply</button></form>`;
  }
  if (v.started) {
    body = html`${body}${inlineForm(me, `/plans/${id}/report`, "Report")}${inlineForm(me, `/plans/${id}/resume`, "Resume rollback")}`;
  }
  return html`${body}<p><a href="/servers/${v.target_id}/apps">&larr; Applications on ${v.target_id}</a></p>`;
}

export function planPage(me, version, v) {
  return layout("Plan", html`${summary(v)}${controls(me, v)}`, me, version);
}

export function jobPage(me, version, job) {
  const body = html`<p>${job.kind} of plan <a href="/plans/${job.plan_id}">${job.plan_id}</a> on ${job.target}</p><pre id="terminal" data-job="${job.id}"></pre><form id="input" method="post" action="/jobs/${job.id}/input">${csrfField(me)}<label>Type into the server's terminal (for example the sudo password; it is not shown or stored): <input type="password" name="line" autocomplete="off"></label><button>Send</button></form><p id="status"></p>`;
  const stop = job.can_stop ? html`<form method="post" action="/jobs/${job.id}/stop">${csrfField(me)}<p>Stop closes the SSH connection. A remote installer may continue; check Report before retrying.</p><button>Stop run</button></form>` : "";
  return layout("Run", html`${body}${stop}`, me, version);
}

// The Python pages' answer to an expired form (CSRF).
export function refusedPage(me, version) {
  return layout("Refused", html`<p>The form expired; reload the page.</p>`, me, version);
}
