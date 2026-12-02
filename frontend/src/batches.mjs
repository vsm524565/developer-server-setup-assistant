// Batch markup is rendered here; authorization and plan decisions stay in Python.
import { html } from "./html.mjs";
import { csrfField, layout } from "./pages.mjs";

export function formPage(me, version, view) {
  const rows = view.servers.map((t) => html`<tr><td><a href="/servers/${encodeURIComponent(t.target_id)}">${t.target_id}</a></td><td>${t.host}</td>${view.testing ? html`<td>${t.lab ? "lab" : ""}</td>` : ""}<td><input type="checkbox" name="targets" value="${t.target_id}"></td></tr>`);
  const options = view.components.map((c) => html`<label><input type="checkbox" name="components" value="${c.id}"> ${c.id} <small>${c.name}</small></label>`);
  return layout("Batch plan", html`<form method="post" action="/plan">${csrfField(me)}<table><tr><th>Server</th><th>Host</th>${view.testing ? html`<th></th>` : ""}<th>Plan</th></tr>${rows}</table><fieldset><legend>Components</legend>${options}</fieldset><label>Operation <select name="operation">${view.operations.map((o) => html`<option value="${o}">${o}</option>`)}</select></label> <label><input type="checkbox" name="all_or_nothing" value="1"> all or nothing</label> ${view.testing ? html`<label><input type="checkbox" name="allow_draft" value="1"> allow drafts (lab servers only)</label> ` : ""}<button>Make plan</button><p class="hint">Several servers make a batch: one approval, applied server by server, stopping at the first failure.</p></form>`, me, version);
}

function planTable(plan) {
  const rows = plan.steps.map((s) => html`<tr class="a-${s.action.toLowerCase()}"><td>${s.component}</td><td>${s.action}</td><td>${s.variant || "-"}</td><td><ul>${s.reasons.map((r) => html`<li>${r}</li>`)}</ul></td></tr>`);
  return html`<p>Plan <code>${plan.plan_id}</code> on <b>${plan.target_id}</b> (${plan.package_manager}) · ${plan.operation.toUpperCase()}${plan.all_or_nothing ? " · ALL OR NOTHING" : ""} · host key <code>${plan.host_key}</code> · created ${plan.created_at}</p><table><tr><th>Component</th><th>Action</th><th>Variant</th><th>Reasons</th></tr>${rows}</table><p>Plan hash <code>${plan.plan_hash}</code></p>`;
}

export function batchPage(me, version, view) {
  const id = encodeURIComponent(view.batch_id);
  let action = "";
  if (view.release_refused) {
    action = html`<p class="error" role="alert">${view.refusal}</p>`;
  } else if (view.state === "planned") {
    const fields = view.confirm.map((c) => html`${c.warnings.map((w) => html`<p class="warn">${w}</p>`)}<label>Type <b>${c.name}</b> to ${c.verb} on every server: <input name="name_${c.name}" autocomplete="off" required></label>`);
    action = html`<form method="post" action="/batches/${id}/approve">${csrfField(me)}<p>One approval for all ${view.plans.length} plans above (each bound to its hash).</p>${fields}<label class="choice"><input type="checkbox" name="reviewed" value="1" required> I reviewed the target, operation and warnings.</label><button>Approve batch</button></form>`;
  } else if (view.state === "approved") {
    action = html`<form method="post" action="/batches/${id}/apply">${csrfField(me)}<button>Apply server by server</button></form>`;
  }
  return layout("Batch", html`<p>State: <b>${view.state}</b></p>${view.plans.map(planTable)}${action}${view.jobs.map((j) => html`<p><a href="/jobs/${encodeURIComponent(j)}">Run ${j}</a></p>`)}`, me, version);
}
