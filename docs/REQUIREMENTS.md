# Project Requirements

## Objective

Provide developers with a guided tool for preparing a Linux server for their
application requirements without requiring them to manually perform routine
Linux administration tasks.

## User

The initial user is a developer who:

- Already has a Linux server.
- Has SSH credentials.
- Has sudo privileges.
- Knows the infrastructure requirements of their application.
- Does not necessarily know how to install or configure those requirements.

## Core Requirements

The tool must:

1. Accept server connection information.
2. Verify server reachability and SSH authentication.
3. Verify sudo privileges.
4. Discover server information.
5. Detect an existing supported control panel.
6. Allow selection of required server components.
7. Detect whether selected components already exist.
8. Install missing components.
9. Validate installed or existing components.
10. Inspect RAM, disk and swap.
11. Support safe swap creation when required.
12. Produce a final server-readiness report.

## Server Discovery

The tool should identify:

- Hostname
- Operating system
- OS version
- Kernel
- CPU architecture
- RAM
- Disk capacity
- Available disk space
- Existing swap

## Safety Requirements

The tool must follow:

Detect → Decide → Change → Verify

Existing working components should not be unnecessarily reinstalled.

Server modifications must only begin after SSH and sudo verification succeeds.

Swap must not be created without checking available disk space.

Failures must be reported rather than silently ignored.

## V1 Exclusions

V1 will not:

- Deploy the developer's application.
- Provide a web frontend.
- Provide a REST API.
- Maintain a centralized server inventory.
- Provide multi-user RBAC.
- Act as a monitoring platform.
- Replace InfraGuard.

These capabilities may be evaluated in later versions.

## Web UI Integration Requirements

These requirements apply to the web UI after the original CLI V1 scope.
See the [Web UI design](design/web-ui.md), the
[design and Claude Code handoff Page](https://chatgpt.com/space/page_bde7d012ad788191acd875120d946cdd)
and the [panel access requirements](design/panels.md).

1. **Workspace and catalog.** Reuse DSSA's sign-in and session. After sign-in,
   show Saved servers and Add server. Open the shared searchable application
   catalog from the saved inventory. Use keyboard-accessible selectable rows.
   Send one target, one or more selected components and one shared operation
   to the existing planner, following Decision A.
   Show installed state and backend reasons for held or blocked plans.
2. **Optional server saving.** Collect SSH connection details and verify the
   host key. Persist the server only when the user selects Save server.
   Otherwise use an expiring connection scoped to the user through plan and
   execution, without creating an inventory entry or leaving an authorized
   key on the target.
3. **Plan approval and jobs.** Show the target, planned action and backend
   findings. Require one explicit approval for the reviewed plan and a
   separate Apply action. Preserve exact plan and host-key binding, expiry,
   single-use approval and sudo verification. Reuse existing jobs for
   progress, results and operator-safe logs.

Verify sign-in and navigation, saved and empty inventories, keyboard
selection, multiple components reaching one plan with one operation, and
blocked-plan handling.
For subsequent changes, verify temporary-connection cleanup and rejected
stale, modified or replayed approvals. Preserve existing local changes and
return changed paths, exact test commands and results, and remaining gaps.
Push and merge require explicit owner approval.
