"""The plan page's state, decided once for both renderers (0.5.0 step 5).

plan_state() decides what the plan page shows and offers: the Python pages
render it with render_controls(), the JSON API sends it to the Node.js
frontend. The rules (who may approve or apply, what a release refuses,
when Report and Resume appear) live here only.

Helpers are read from bridge.webui.app at call time, so tests that patch
them there (approver, already_run_summary, ...) patch both renderers.
"""

import html
import json

from bridge.components import run


def esc(value):
    return html.escape("" if value is None else str(value), quote=True)


def already_run_summary(plan_id):
    """{status, outcomes} of a plan that ran, read from this machine, or None."""

    saved = run.runs_dir() / plan_id / "summary.json"
    if not saved.is_file():
        return None
    try:
        summary = json.loads(saved.read_text())
        outcomes = ", ".join(f'{r.get("component")}: {r.get("outcome")}' for r in summary.get("results", []))
        status = summary.get("status", "?")
    except (OSError, ValueError, AttributeError, TypeError):
        status, outcomes = "?", ""
    return {"status": str(status), "outcomes": outcomes}


def plan_state(app, user, plan_id):
    """(view, plan). view["historical"]: a plan of an ended temporary
    connection (read-only page, not decided here); plan is then the stored one."""

    from bridge.webui import app as webapp
    from bridge.components.approval import default_state_dir
    from bridge.components.risk import risky_steps

    if not webapp.PLAN_ID_RE.fullmatch(plan_id):
        raise ValueError("Invalid plan ID.")
    # Authorize from the stored plan and its recorded owner first: the
    # preflight reads the target's current connection, which a historical
    # temporary plan no longer has (Codex review of 839a377).
    _, stored, _ = run.load_plan(plan_id)
    if not app.may_see(user, stored["target"]["target_id"], plan_id=plan_id):
        raise KeyError("No such plan.")
    if app.historical(plan_id, stored["target"]["target_id"]):
        return {"historical": True, "plan_id": plan_id}, stored
    _, plan, _, _, check = app.check(plan_id)
    release = not app.config.testing
    approvals = default_state_dir() / "approvals" / plan_id
    approved = (approvals / "approval.json").exists()
    used = (approvals / "consumed").exists()
    by = webapp.approver(plan_id) if approved else None
    runnable = plan.get("runnable", [])
    skipped = [s["component"] for s in plan["steps"] if s["component"] in runnable and s["action"] == "SKIP"]
    steps = []
    for step in plan["steps"]:
        action, variant, reasons = webapp.shown_step(step, release)
        steps.append({"component": step["component"], "action": action, "variant": variant, "reasons": reasons})
    view = {
        "historical": False, "plan_id": plan["plan_id"], "target_id": plan["target"]["target_id"],
        "package_manager": plan["package_manager"], "operation": plan["operation"],
        "all_or_nothing": bool(plan.get("all_or_nothing")), "host_key": plan["target"]["host_key_sha256"],
        "created_at": plan["created_at"], "steps": steps, "runnable": runnable,
        "changes": [c for c in runnable if c not in skipped], "skipped": skipped,
        "held": [s["component"] for s in plan["steps"] if s["component"] not in runnable],
        "already_run": webapp.already_run_summary(plan_id),
        "issues": [], "nothing_runnable": False, "release_refused": False,
        "control": None, "approved_by": by, "confirm": [], "started": False,
    }
    # A plan runs once; after that only its result (Report) makes sense.
    if view["already_run"]:
        return view, plan
    issues = list(check["issues"])
    if not runnable:
        view["nothing_runnable"] = True
        issues = [i for i in issues if i != "Nothing in the plan is runnable."]
    view["issues"] = issues
    if check.get("release_refused"):
        view["release_refused"] = True
        return view, plan  # no approve, apply or run controls
    if check["verification_only"] and check["passed"]:
        view["control"] = "verify"
    elif check["passed"] and not approved:
        view["control"] = "approve"
        view["confirm"] = [{"name": name, "what": what, "warnings": list(warnings)}
                           for name, what, warnings in risky_steps(plan, include_drafts=True)]
    elif approved and not used and by not in (None, user):
        view["control"] = "approved_other"
    elif approved and not used:
        view["control"] = "apply"
    # Report and Resume rollback only once the plan has been applied.
    view["started"] = bool(used or (run.runs_dir() / plan_id).exists() or any(
        j.plan_id == plan_id for j in app.jobs.recent(1000)))
    return view, plan


def render_already_run(summary):
    if not summary:
        return ""
    outcomes = summary["outcomes"]
    return (f'<p>Already run: status <b>{esc(summary["status"])}</b>'
            f'{" (" + esc(outcomes) + ")" if outcomes else ""}. A plan runs only once; '
            f'make a new plan to run again.</p>')


def render_controls(view, csrf_field):
    """Everything after the plan summary on the Python plan page."""

    from bridge.webui.app import REVIEWED_BOX

    plan_id, target = view["plan_id"], view["target_id"]
    if view["already_run"]:
        return (render_already_run(view["already_run"])
                + f'<form method="post" action="/plans/{plan_id}/report" class="inline">{csrf_field}'
                  f'<button>Report</button></form>')
    body = ""
    if view["nothing_runnable"]:
        body += (f'<p class="notice" role="status">Nothing in this plan can run on <b>{esc(target)}</b>: '
                 f'the planner held or blocked every step. Its reasons are in the table above.</p>')
    if view["issues"]:
        body += "<ul class='error'>" + "".join(f"<li>{esc(i)}</li>" for i in view["issues"]) + "</ul>"
    if view["release_refused"]:
        return body
    control, by = view["control"], view["approved_by"]
    if control == "verify":
        body += (f'<form method="post" action="/plans/{plan_id}/apply">{csrf_field}'
                 f'<p>Verification only: no approval needed.</p><button>Run verification</button></form>')
    elif control == "approve":
        fields = "".join(
            "".join(f'<p class="warn">{esc(w)}</p>' for w in c["warnings"])
            + f'<label>Type <b>{esc(c["name"])}</b> to {esc(c["what"])}: '
              f'<input name="name_{esc(c["name"])}" autocomplete="off" required></label>'
            for c in view["confirm"])
        body += (f'<form method="post" action="/plans/{plan_id}/approve">{csrf_field}'
                 f'<p>Approving runs exactly: <b>{esc(", ".join(view["runnable"]))}</b> (single use, '
                 f'30 minutes from planning). Only you can apply it.</p>{fields}'
                 f'{REVIEWED_BOX}<button>Approve plan</button></form>')
    elif control == "approved_other":
        body += f'<p class="notice">Approved by <b>{esc(by)}</b>; only {esc(by)} can apply it.</p>'
    elif control == "apply":
        body += (f'<form method="post" action="/plans/{plan_id}/apply">{csrf_field}'
                 f'<p>Approved by {esc(by or "you")}. Apply is a separate step: it logs in first; '
                 f'sudo will ask on the server, in the run page.</p>'
                 f'<button>Apply</button></form>')
    if view["started"]:
        for kind in ("report", "resume"):
            body += (f'<form method="post" action="/plans/{plan_id}/{kind}" class="inline">{csrf_field}'
                     f'<button>{"Report" if kind == "report" else "Resume rollback"}</button></form>')
    body += f'<p><a href="/servers/{esc(target)}/apps">&larr; Applications on {esc(target)}</a></p>'
    return body
