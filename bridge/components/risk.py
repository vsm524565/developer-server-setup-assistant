"""Which planned steps need the component's name typed (decision 4).

Shared by the command line (main.py) and the web UI, so both ask for the
same confirmations:
- REMOVE: always;
- ADOPT: always (it changes what DSSA may later remove);
- UPDATE: when it restarts a running service or cannot be undone;
- INSTALL of a control panel (4.48): always; a panel whose installer makes
  disclosed host changes (SELinux, firewall) also needs those accepted, by
  typing "<component>-host-changes". The disclosure is in the plan, so the
  acceptance is bound to the plan's hash like the approval.
Drafts are confirmed at plan time (4.34) and are not listed here.
"""


def risky_steps(plan, include_drafts=False):
    """[(component, verb, [warnings])] for the runnable steps that need a typed name.

    include_drafts: the web UI confirms draft components at approval (the
    command line confirms them at plan time instead)."""

    out = []
    if include_drafts and plan.get("allow_draft"):
        for step in plan["steps"]:
            if (step["component"] in plan["runnable"] and step.get("support") == "draft"
                    and step["action"] == "INSTALL" and not (step.get("details") or {}).get("panel")):
                out.append((step["component"], "install this draft component (lab servers only)", []))
    for step in plan["steps"]:
        if step["component"] not in plan["runnable"]:
            continue
        action, details = step["action"], step.get("details") or {}
        warnings = []
        if action in ("REMOVE", "UPDATE") and not details.get("reversible", True):
            what = "removal" if action == "REMOVE" else "update"
            warnings.append(f"This {what} is NOT reversible (no package file for "
                            + ", ".join(f"{u['package']} {u['version']}" for u in details["unavailable"]) + ").")
        if action == "UPDATE" and details.get("running_units"):
            warnings.append(f"The update restarts running service(s): {', '.join(details['running_units'])}.")
        if action == "INSTALL" and details.get("panel"):
            # Panels (4.48): not reversible unless the vendor has an uninstaller.
            if not details.get("reversible"):
                warnings.append("Not reversible: the panel takes over the server. Take a VM snapshot first.")
            out.append((step["component"], "install this control panel", warnings))
            if details.get("disclosure"):
                out.append((f'{step["component"]}-host-changes', "accept these host changes by the vendor installer",
                            [f'Host changes: {details["disclosure"]}']))
            continue
        if action == "REMOVE":
            out.append((step["component"], "remove it", warnings))
        elif action == "ADOPT":
            out.append((step["component"], "let DSSA manage (and later remove) it", warnings))
        elif action == "UPDATE" and warnings:
            out.append((step["component"], "update it", warnings))
    return out
