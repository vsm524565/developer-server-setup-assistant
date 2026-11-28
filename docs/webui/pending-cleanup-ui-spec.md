# Pending Cleanup UI Specification (DSSA Web UI)

**Status:** Design specification — Round 2 revision (no code changes in this pass)
**Baseline:** `architecture/layered-platform` @ `0b9cdd3`

**Round 2 decisions:** For authenticated, CSRF-valid retry submissions that
resolve to `refused`, use `303` and the generic session flash in §6.2.
Keep `App.end_temporary(user, target, reason, connection) -> bool` for
existing callers. Add a structured result path for the HTTP handler that
shares the cleanup operation and reports its settled outcome.
If the reservation is released but a leftover folder remains, describe
the released reservation without guaranteeing that enrollment will succeed.
After an unlocked retry precheck, revalidate identity and ownership before
returning owner-specific information or accepting the claim.
**References:** `bridge/webui/app.py`, `bridge/webui/auth.py`, `bridge/webui/static/style.css`, `docs/webui/dssa-design-preview.html`

---

## 1. Problem & Goal

When a temporary ("This setup only") server connection cannot finish cleanup cleanly — after a lost SSH reply (`RemovalUnknown`), a restart mid-removal, a failed local retirement write (`mark_ended` failure while `temp_dir` still exists), or an unreadable state/intent file — `App.cleanup_pending` keeps the server name reserved so no new connection can reuse it prematurely.

Today, that pending state is invisible in the Web UI. An operator only hits the reservation at the end of **Add server** (after scanning host keys and typing the SSH password) when `reserve_name()` fails on a generic `"Not done"` page.

**Goal:** Surface pending cleanup to its owner on Workspace, prevent cross-user state leaks on reserved names and retry endpoints, share one atomic claim between manual retry and the sweeper, distinguish remote key expiry from local name release, map every banner to a verifiable backend result, and keep the entire flow server-rendered (usable with keyboard only and JavaScript disabled).

---

## 2. Two Distinct Milestones: Key Expiry vs. Name Release

The UI must never conflate remote key expiry with release of the server name (`bridge/webui/app.py`, lines 648–674):

1. **Key expiry (`expires`, shown as `HH:MM UTC`):** The temporary SSH key stops working on the remote server at its `expiry-time`.
2. **Name release (`outcome == "done"`):** DSSA releases the server name only after local retirement completes (`mark_ended()` succeeds or the temporary folder is cleared/moved aside) and `_settle()` removes the target from `cleanup_pending`.

If `time.time() >= meta["expires"]` while local retirement is still stuck (`retire_only=True`, `stuck=True`) or state/intent files are unreadable, **the remote key has expired, but the name remains reserved** until local retirement succeeds or the Web UI host state is repaired.

---

## 3. Current vs. Proposed Behavior

| Surface / Flow | Current (`app.py` / `auth.py` @ `0b9cdd3`) | Proposed |
|---|---|---|
| **Workspace (`/`)** | `workspace()` renders only `temporary_of(user)`. `cleanup_pending` is never shown. | Render an owner-scoped **"Pending access cleanup"** section whenever `pending_cleanup_of(user)` is non-empty, distinguishing active removal, retry waiting, local retirement (including post-expiry), and host-repair states. |
| **Add server (`/servers/scan`, `/servers/enrol`)** | `post_scan()` does not check name availability; `post_enrol()` → `reserve_name()` fails late on `"Not done"`, losing form inputs and exposing `"still being removed"` to non-owners. | Pre-check in `post_scan()` (keeping `reserve_name()` authoritative in `post_enrol()`). Return **one identical generic collision response** for every non-owner collision at both scan and enrol; show owner-specific pending guidance only to the entry's owner. Re-render `/servers/add` with non-secret fields preserved. |
| **Manual retry & sweeper** | Only the 60-second `dssa-temp-sweeper` calls `resume_cleanup()`. No manual retry route exists. | Share one atomic claim helper (`_claim_pending_cleanup`) between `resume_cleanup()` and `retry_cleanup()` (`POST /servers/<target>/cleanup/retry`). Return **one identical generic refusal** for absent, foreign-owner, unknown-owner (`owner is None`), or stale-tag requests. |
| **Flash banners & `Sessions`** | `Sessions.get()` returns a shallow copy (`dict(session)`, `auth.py:136`); no flash mechanism exists; `POST /servers/<target>/end` either redirects silently or raises `ValueError`. | Add thread-safe `Sessions.set_flash(token, flash)` / `Sessions.pop_flash(token)` under `self._lock`. Map every `end_temporary` and `retry_cleanup` outcome to a verifiable result code and PRG flash banner on `/`. |

---

## 4. Owner-Visible Pending State (Workspace `/`)

### 4.1 Visibility & Privacy Rules
- Render a `cleanup_pending` entry on `/` **only** when `meta.get("owner") == session["user"]`.
- Never display another user's pending server name, host, expiry, or connection tag.
- Entries with `owner is None` (unreadable `meta.json` with no readable intent) are **never** shown on any user's Workspace; they still reserve the name via `reserve_name()` and trigger only the generic non-owner collision response.
- Omit the **"Pending access cleanup"** section entirely when `pending_cleanup_of(user)` is empty.

### 4.2 Pending Sub-States (Mapped to Backend Conditions)

| Sub-state (`state`) | Exact backend condition (`cleanup_pending[target]`) | Status chip | Key expiry & name release copy | Retry button |
|---|---|---|---|---|
| `removing` | `meta.get("ending") is True` | `Removing…` (`.chip.warn`) | *"Cleanup is running now. Reload in a moment to check whether the name was released."* | Disabled (`disabled`) |
| `pending` | Not `ending`, not `retire_only`, not `unreadable`, intent readable, `now < expires` | `Cleanup pending` (`.chip.warn`) | *"Remote key removal was not confirmed. Key expires at HH:MM UTC; name stays reserved until cleanup finishes and local retirement completes. Automatic retry runs every 60 seconds."* | Enabled: **Retry cleanup** |
| `retiring` | Not `ending`, `retire_only=True`, not `unreadable`, intent readable, `now < expires` | `Retiring locally` (`.chip.warn`) | *"Remote key is already gone. Waiting to finish local retirement so this name can be released."* | Enabled: **Retry cleanup** |
| `expired_retiring` | Not `ending`, not `unreadable`, intent readable, `now >= expires` (whether `retire_only=True` or awaiting final retirement sweep) | `Key expired · retiring` (`.chip.warn`) | *"Temporary key expired at HH:MM UTC and no longer logs in, but local retirement is still pending. Name stays reserved until local retirement finishes."* | Enabled: **Retry cleanup** |
| `needs_repair` | `meta.get("unreadable") is True` **or** intent file unreadable (`intent_allows_retry` is `False`) | `Needs host repair` (`.chip.bad`) | *"Cleanup state on the web UI host cannot be read, so automatic retry is paused. Even after the key expires at HH:MM UTC, this name stays reserved until the record is repaired on the host."* *(Omit expiry time if `expires` is `None`.)* | Hidden |

### 4.3 Mock Data & Server-Rendered Layout

Mock dataset (owner: `alice`, current time: `14:50 UTC`):

| Server | Host | Status | Key expiry | Next step | Action |
|---|---|---|---|---|---|
| `staging-02` | `192.0.2.42` | `Cleanup pending` | `15:20 UTC` | Remote removal unconfirmed; auto-retry every 60s. | `[ Retry cleanup ]` |
| `db-lab-1` | `192.0.2.51` | `Key expired · retiring` | `14:35 UTC` (expired) | Key expired; retrying local retirement to release name. | `[ Retry cleanup ]` |
| `edge-test` | `—` | `Needs host repair` | `14:40 UTC` (expired) | Record unreadable on web UI host; name stays reserved until repaired. | *(None)* |

```html
<section aria-labelledby="pending-cleanup-heading" class="card">
  <h2 id="pending-cleanup-heading">Pending access cleanup</h2>
  <p class="hint">
    These temporary connections are no longer active. Remote keys stop working at their
    expiry time, while each server name stays reserved until local retirement completes.
    Only you can see your entries.
  </p>
  <table>
    <caption class="visually-hidden">Temporary server names awaiting access cleanup</caption>
    <thead>
      <tr>
        <th scope="col">Server</th>
        <th scope="col">Host</th>
        <th scope="col">Status</th>
        <th scope="col">Key expiry</th>
        <th scope="col">Action</th>
      </tr>
    </thead>
    <tbody>
      <tr>
        <td><strong>db-lab-1</strong></td>
        <td><code>192.0.2.51</code></td>
        <td>
          <span class="chip warn">Key expired · retiring</span>
          <span class="desc">Temporary key expired at 14:35 UTC; local retirement is still pending so this name remains reserved.</span>
        </td>
        <td>14:35 UTC (expired)</td>
        <td>
          <form method="post" action="/servers/db-lab-1/cleanup/retry" class="inline">
            <input type="hidden" name="csrf" value="…">
            <input type="hidden" name="connection" value="dssa-temp-…">
            <button aria-label="Retry cleanup for db-lab-1">Retry cleanup</button>
          </form>
        </td>
      </tr>
    </tbody>
  </table>
</section>
```

---

## 5. Reserved-Name Feedback (`Add server`)

### 5.1 Single Generic Collision Response for Every Non-Owner
To prevent cross-user enumeration of whether a name is saved, active, enrolling, or in another/unknown user's `cleanup_pending`, **every non-owner collision** at both `POST /servers/scan` and `POST /servers/enrol` returns the **exact same HTTP status (`409 Conflict`) and copy**:

> **Non-owner generic collision (`role="alert"`, `id="name-error"`):**
> `The server name staging-02 is not available. Choose a different server name, or try again later.`

This single response covers:
- a saved server in inventory,
- another user's active temporary server (`self.temporary`),
- an in-flight enrollment (`self.connecting`),
- another user's `cleanup_pending` entry, and
- an unknown-owner `cleanup_pending` entry (`owner is None`).

### 5.2 Owner-Specific Collision Responses
Shown **only** when the signed-in user owns the colliding entry:

- **Owner's own `cleanup_pending` (retryable: `pending`, `retiring`, `expired_retiring`, `removing`):**
  > `staging-02 is still reserved while DSSA finishes cleaning up your earlier temporary connection (key expiry: 15:20 UTC). Check or retry cleanup on your Workspace, or choose a different server name below.` *(Includes link to `/#pending-cleanup-heading`.)*
- **Owner's own `cleanup_pending` (`needs_repair`):**
  > `staging-02 is still reserved because DSSA cannot read its cleanup record on the web UI host. Automatic retry is paused until the record is repaired on the host; choose a different server name below.`
- **Owner's own active temporary server (`self.temporary[name]["owner"] == user`):**
  > `You already have an active temporary connection named staging-02. Open it from your Workspace or choose a different server name below.`

### 5.3 Form Preservation
On `409 Conflict` (collision) or `400 Bad Request` (invalid name syntax), re-render `/servers/add` with `name`, `host`, `port`, `user`, `lab`, and `save` preserved, `aria-invalid="true"` and `aria-describedby="name-error"` on `<input name="name">`, and **never** include or echo any SSH password. `reserve_name()` in `add_temporary()` / `add_saved()` remains the authoritative lock at `POST /servers/enrol`.

---

## 6. Atomic Retry Claim & Generic Refusal

### 6.1 Shared Atomic Claim (`App._claim_pending_cleanup`)
Both the 60-second sweeper (`resume_cleanup()`) and manual retry (`retry_cleanup(user, target, connection)`) must acquire the entry through **one shared helper** so a manual retry and background sweep never double-run or race on `reread_pending()`:

1. Under `self.lock`, look up `meta = self.cleanup_pending.get(target)`.
2. **Manual caller (`owner` and `connection` required):**
   - If `meta is None`, `meta.get("owner") != owner` (covers foreign owner **and** `owner is None`), or `meta.get("tag") != connection` (covers stale/mismatched tags): return `("refused", None)`.
3. If `meta.get("ending")`: return `("in_progress", None)`.
4. If `meta.get("unreadable")`: release lock, call `self.reread_pending(target, meta)`; if `None`, return `("needs_repair", None)` (otherwise re-validate under lock that `cleanup_pending.get(target)` is the refreshed `meta` and matches `owner`/`connection` if manual).
5. Check `self.intent_allows_retry(meta)` (without modifying an unreadable intent); if `False`, return `("needs_repair", None)`.
6. Re-acquire `self.lock`: confirm `self.cleanup_pending.get(target) is meta` and not `meta.get("ending")` (if manual, confirm `owner` and `tag` still match); set `meta["ending"] = True` and return `("claimed", meta)`.
7. Execute `_remove_connection(meta["owner"], target, meta, reason, self.cleanup_pending, resumed=True)` in a `try/finally` where `_settle()` clears `ending` under `self.lock`.

### 6.2 Single Generic Refusal for Manual Retry (`POST /servers/<target>/cleanup/retry`)
When `_claim_pending_cleanup` returns `"refused"` (or `target` fails `TARGET_RE` or `connection` is empty), return **one identical response** for all four cases — **absent target, foreign owner, unknown owner (`owner is None`), and stale/mismatched `connection` tag**:
- HTTP `303 See Other` → `/`
- Session flash (`role="status"`, `.notice`):
  > `That pending cleanup is no longer available for this connection.`

No HTTP status difference, no redirect difference, and no wording difference between the four cases.

---

## 7. Verifiable Backend Result → Banner Mapping

Every flash banner on `/` corresponds to a single verifiable backend result code stored via `Sessions.set_flash(token, ...)` and popped once via `Sessions.pop_flash(token)` on `GET /`.

### 7.1 `POST /servers/<target>/end` (`end_temporary`)

| Backend result code | Verifiable backend condition (`app.py`) | Style & ARIA | Exact banner copy |
|---|---|---|---|
| `removed` | `_remove_connection` settled `outcome == "done"`, `removed=True`, audit succeeded | `.notice.ok` · `role="status"` | `Temporary access to <target> was removed. The name <target> is now available again.` |
| `expired` | `_remove_connection` settled `outcome == "done"`, `expired=True`, audit succeeded | `.notice.ok` · `role="status"` | `Temporary key for <target> had already expired and local state was cleared. The name <target> is now available again.` |
| `done_audit_failed` | `_remove_connection` settled `outcome == "done"`, `self.audit()` raised `OSError` | `.notice` · `role="alert"` | `Access to <target> ended and the name was released, but the web UI audit log could not be written.` |
| `pending_unknown` | `_remove_connection` settled `outcome == "pending"`, `unknown=True` (`RemovalUnknown`) | `.notice` · `role="status"` | `Access to <target> is no longer active, but remote removal was not confirmed. DSSA will retry every 60 seconds; the name stays reserved until cleanup and local retirement finish.` |
| `pending_retire` | `_remove_connection` settled `outcome == "pending"`, `retire_only=True` (`stuck=True` after `removed` or `expired`) | `.notice` · `role="status"` | `Remote access to <target> is gone, but local retirement could not be recorded yet. DSSA will retry every 60 seconds; the name stays reserved until local retirement finishes.` |
| `busy` | `actions.get(target)` or `running_on(target)` or `meta.get("ending")` | `.error` · `role="alert"` | `Access to <target> could not be ended yet because a run or another cleanup is in progress. Try again once it finishes.` |
| `refused_active` | `_remove_connection` settled `outcome == "refused"` (key confirmed still present or pre-cleanup intent failed; stays in `self.temporary`) | `.error` · `role="alert"` | `Access to <target> could not be removed and remains active until <HH:MM UTC>. Try again shortly.` |
| `stale` | Not in `self.temporary`, foreign owner, or `tag != connection` | `.notice` · `role="status"` | `That access to <target> has already ended, so nothing was removed.` |

### 7.2 `POST /servers/<target>/cleanup/retry` (`retry_cleanup`)

| Backend result code | Verifiable backend condition | Style & ARIA | Exact banner copy |
|---|---|---|---|
| `removed` | Claimed; `_remove_connection` settled `outcome == "done"`, `removed=True`, audit succeeded | `.notice.ok` · `role="status"` | `Cleanup finished for <target>. Temporary access was removed and the name is now available again.` |
| `expired` | Claimed; `_remove_connection` settled `outcome == "done"`, `expired=True`, audit succeeded | `.notice.ok` · `role="status"` | `Cleanup finished for <target>: the temporary key had expired and local retirement completed. The name is now available again.` |
| `done_audit_failed` | Claimed; `_remove_connection` settled `outcome == "done"`, `self.audit()` raised `OSError` | `.notice` · `role="alert"` | `Cleanup finished for <target> and the name was released, but the web UI audit log could not be written.` |
| `pending_unknown` | Claimed; `_remove_connection` settled `outcome == "pending"`, `retire_only` is False | `.notice` · `role="status"` | `Cleanup for <target> is still pending (remote removal was not confirmed). DSSA will retry every 60 seconds.` |
| `pending_retire` | Claimed; `_remove_connection` settled `outcome == "pending"`, `retire_only=True` (key removed or expired, local retirement still stuck) | `.notice` · `role="status"` | `Remote access to <target> is gone, but local retirement is still pending. The name remains reserved; DSSA will retry every 60 seconds.` |
| `in_progress` | `_claim_pending_cleanup` saw `meta.get("ending") is True` | `.notice` · `role="status"` | `Cleanup for <target> is already running. Reload this page in a moment to check whether it finished.` |
| `needs_repair` | `reread_pending` returned `None` or `intent_allows_retry` returned `False` | `.error` · `role="alert"` | `Cleanup for <target> cannot retry because its state or cleanup intent on the web UI host is unreadable. Repair the record on the host first.` |
| `refused` | Absent, foreign owner, `owner is None`, or stale/mismatched `connection` tag | `.notice` · `role="status"` | `That pending cleanup is no longer available for this connection.` |

---

## 8. Backend Support Required

Existing invariants (`reserve_name` lock, `cleanup_pending` persistence, `intent_allows_retry`, `retire_only`, `may_see`, and the 60s sweeper) stay intact. Required bounded additions:

1. **`bridge/webui/auth.py` (`Sessions`):** Add `set_flash(token, flash)` and `pop_flash(token)` under `self._lock` (because `Sessions.get()` returns a shallow copy `dict(session)`). Drop flash automatically on logout or session expiry.
2. **`bridge/webui/app.py` (`App`):**
   - `pending_cleanup_of(user)`: returns owner-filtered view dicts (`target_id`, `host`, `tag`, `expires`, `state`) using a read-only check of `intent_allows_retry` / `unreadable` / `ending` / `retire_only` / `now >= expires`.
   - `_claim_pending_cleanup(target, *, owner=None, connection=None)`: single atomic claim helper shared by `resume_cleanup()` and `retry_cleanup(user, target, connection)`.
   - `retry_cleanup(user, target, connection)` returning one of the 8 result codes in §7.2.
   - Structured result wrapper (or return value) for `end_temporary()` mapping to the 8 result codes in §7.1 without breaking existing callers/tests.
   - Read-only `check_name_availability(user, name)` helper called in `post_scan()` (and mirrored in `post_enrol()` error handling) to separate owner-specific pending/active collisions from the single generic non-owner collision.
3. **`bridge/webui/app.py` (`Handler`):**
   - Render popped session flash at the top of `<main>` immediately after `<h1>Workspace</h1>`.
   - Render **"Pending access cleanup"** table in `workspace()` when `pending_cleanup_of(user)` is non-empty.
   - Add `POST /servers/<target>/cleanup/retry` (CSRF + PRG redirect to `/`).
   - Update `POST /servers/scan` and `POST /servers/enrol` collision handling to re-render `/servers/add` (`409 Conflict`) with preserved non-secret fields.
4. **`bridge/webui/static/style.css`:** Add `.chip.bad { color: var(--bad); }` and `.notice.ok { border-color: #12664a; color: #12664a; }` with `@media (prefers-color-scheme: dark)` parity (`#6fd3a8`).

---

## 9. No-JavaScript Accessibility & Acceptance Cases

### 9.1 No-JavaScript Focus, Announcement & Contrast Checks
All checks below must pass **with JavaScript disabled**:

1. **Full server-rendered flow:** Viewing pending entries on `/`, submitting **Retry cleanup**, reading PRG flash banners, and encountering + correcting a reserved-name collision on `/servers/add` work completely without JavaScript.
2. **Deterministic DOM order (no JS `.focus()` dependency):**
   - On `GET /` after PRG redirect, the flash banner is the **first element** inside `<main>` immediately after `<h1>Workspace</h1>`, carrying `role="status"` (non-error) or `role="alert"` (error/audit failure). Because full-page navigation resets focus to document top without JS, this guarantees reading order and keyboard `Tab` order reach the banner before any cards or tables. *(Optional progressive JS may call `.focus()` on a `tabindex="-1"` banner, but tests must verify accessibility with JS off.)*
   - On `409 Conflict` / `400 Bad Request` re-render of `/servers/add`, the alert banner (`id="name-error"`, `role="alert"`) appears directly above `<form>`, and `<input name="name">` carries `aria-invalid="true"` and `aria-describedby="name-error"`.
3. **Landmarks, headings & tables:** `<section aria-labelledby="pending-cleanup-heading">`, logical heading levels (`<h1>` → `<h2>`), `<caption class="visually-hidden">`, and `<th scope="col">` on every column header.
4. **Disambiguated controls & focus ring:** Every retry button uses `aria-label="Retry cleanup for <server>"`; every interactive control shows `:focus-visible` outline; no keyboard traps.
5. **Contrast & non-color cues:** `.chip.warn`, `.chip.bad`, and `.chip.ok` pair explicit text with borders and meet WCAG 2.1 AA contrast (≥ 4.5:1) in both light and `prefers-color-scheme: dark` modes.

### 9.2 Required Acceptance Test Cases

| # | Scenario | Expected verifiable outcome |
|---|---|---|
| **AC-1** | **Owner vs. non-owner visibility & collision parity** | `alice` has `staging-02` in `cleanup_pending`. `alice` sees `staging-02` on `/` and owner-specific collision copy + Workspace link on `/servers/scan` and `/servers/enrol`. `bob` sees **no** pending section on `/`, receives the exact generic `409` copy on `/servers/scan` and `/servers/enrol` (identical to colliding with a saved server or `owner is None` entry), and gets the generic `refused` PRG flash if posting directly to `/servers/staging-02/cleanup/retry`. |
| **AC-2** | **Unknown-owner (`owner is None`) entry** | Unreadable `meta.json` with no readable intent for `orphan-1`. Neither `alice` nor `bob` sees `orphan-1` on `/`. Both receive the exact generic `409` collision response at scan and enrol, and the generic `refused` flash on direct retry POST. |
| **AC-3** | **Stale `connection` tag on retry** | `alice` submits `POST /servers/staging-02/cleanup/retry` with an old `connection` tag (either after cleanup already finished, or after a newer pending connection reused `staging-02`). Backend returns `refused` with the exact same `303` → `/` generic flash as absent/foreign/unknown-owner; no SSH call runs and any newer connection is untouched. |
| **AC-4** | **Manual retry during an active sweep** | Sweeper holds `meta["ending"] = True` via `_claim_pending_cleanup` on `staging-02`. `alice` clicks **Retry cleanup** concurrently. Shared claim returns `in_progress`, makes **zero** duplicate SSH/retirement calls, and shows the `in_progress` banner on `/`. |
| **AC-5** | **Key expiry with local retirement still pending** | `db-lab-1` has `now >= expires` and `retire_only=True` (local `mark_ended` failed and folder still exists). `/` shows `Key expired · retiring` copy explicitly stating the key expired while the name remains reserved. `reserve_name("db-lab-1")` still blocks new connections. Clicking **Retry cleanup** runs local retirement only (no SSH call); once retirement succeeds, result is `expired` and the name is released. |
| **AC-6** | **Unreadable state or unreadable intent (`needs_repair`)** | `edge-test` has unreadable `meta.json` (with readable intent naming `alice`) or an unreadable intent file. `/` shows `Needs host repair` with **no** Retry button. Direct POST to `/servers/edge-test/cleanup/retry` by `alice` with matching tag returns `needs_repair`, leaves the intent file untouched, makes **zero** SSH calls, and flashes the `needs_repair` alert. |
| **AC-7** | **No-JS keyboard & ARIA check** | With JS disabled, verify `aria-invalid="true"` + `aria-describedby="name-error"` on `/servers/add` `409` re-render, `<caption class="visually-hidden">` + `<th scope="col">` + `aria-label="Retry cleanup for …"` on `/`, and single-use flash pop (reloading `/` clears the banner). |
