"""Structured Batch screens and owner-authorized actions for the frontend."""

import re

from bridge.components import run
from bridge.components.approval import plan_digest
from bridge.components.risk import risky_steps

BATCH_ID_RE = re.compile(r"^[0-9a-f]{16}$")


def get_form(app, user):
    from bridge.webui.app import OPERATIONS
    return {
        "testing": app.config.testing,
        "servers": [{"target_id": t["target_id"], "host": t["host"], "lab": app.lab(t)}
                    for t in app.targets() if app.may_see(user, t["target_id"])],
        "components": [{"id": a["id"], "name": a["name"]}
                       for a in sorted(app.catalog(), key=lambda a: a["id"])],
        "operations": list(OPERATIONS),
    }


def create(app, user, body):
    targets, components = body.get("targets"), body.get("components")
    operation = body.get("operation", "install")
    if (not isinstance(targets, list) or not isinstance(components, list)
            or not all(isinstance(v, str) for v in targets + components)
            or not isinstance(operation, str)):
        raise ValueError("Targets and components must be lists of text; operation must be text.")
    ids = app.make_plans(user, targets, components, operation,
                         body.get("all_or_nothing") is True, body.get("allow_draft") is True)
    if len(ids) == 1:
        return {"plan_id": ids[0]}
    return {"batch_id": app.new_batch(user, ids)}


def _batch(app, user, batch_id):
    batch = app.batches.get(batch_id) if BATCH_ID_RE.fullmatch(batch_id) else None
    if batch is None or batch.get("user") != user:
        raise KeyError("No such batch.")
    return batch


def get_view(app, user, batch_id):
    from bridge.webui.app import TESTING_PLAN_REFUSED, shown_step
    batch = _batch(app, user, batch_id)
    plans, confirm, seen = [], [], set()
    refused = False
    for plan_id in batch["plans"]:
        data, plan, _ = run.load_plan(plan_id)
        if not app.may_see(user, plan["target"]["target_id"], plan_id=plan_id):
            raise KeyError("No such batch.")
        steps = []
        for step in plan["steps"]:
            action, variant, reasons = shown_step(step, not app.config.testing)
            steps.append({"component": step["component"], "action": action,
                          "variant": variant, "reasons": reasons})
        plans.append({"plan_id": plan_id, "target_id": plan["target"]["target_id"],
                      "package_manager": plan["package_manager"], "operation": plan["operation"],
                      "host_key": plan["target"]["host_key_sha256"], "created_at": plan["created_at"],
                      "all_or_nothing": bool(plan.get("all_or_nothing")), "steps": steps,
                      "plan_hash": plan_digest(data)})
        refused = refused or app.release_refuses(plan)
        for name, verb, warnings in risky_steps(plan, include_drafts=True):
            if name not in seen:
                confirm.append({"name": name, "verb": verb, "warnings": warnings})
                seen.add(name)
    return {"batch_id": batch_id, "state": batch["state"], "plans": plans,
            "confirm": confirm, "release_refused": refused,
            "refusal": TESTING_PLAN_REFUSED if refused else None,
            "jobs": list(batch["jobs"])}


def approve(app, user, batch_id, names, reviewed):
    from bridge.components.approval import CONFIRMATION
    from bridge.webui.app import ApprovalError
    view = get_view(app, user, batch_id)
    if view["release_refused"]:
        raise ApprovalError(view["refusal"])
    if view["state"] != "planned":
        raise ApprovalError("This batch is no longer waiting for approval.")
    if not isinstance(names, dict) or not all(isinstance(v, str) for v in names.values()):
        raise ValueError("Names must map confirmation names to text.")
    app.approve_batch(user, batch_id, {**names, "_confirm": CONFIRMATION if reviewed is True else ""})
    return {}


def apply(app, user, batch_id):
    from bridge.webui.app import ApprovalError
    view = get_view(app, user, batch_id)
    if view["release_refused"]:
        raise ApprovalError(view["refusal"])
    app.apply_batch(user, batch_id)
    return {}
