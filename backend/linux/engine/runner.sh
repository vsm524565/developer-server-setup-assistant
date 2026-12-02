#!/usr/bin/env bash

# Target-side run control for apply, report and resume (Milestone 4.34).
#
# The laptop stages a bundle (engine + plan + definitions), root copies it
# into /var/lib/dssa/stage and checks its digest, then calls one of:
#
#   runner_start PLAN_ID    start apply_plan detached (setsid), follow its
#                           log, then send the result files back
#   runner_report PLAN_ID   send the files of an earlier run back
#   runner_resume PLAN_ID   resume_rollback an interrupted run
#
# The detached run survives a dropped SSH session; `main.py report`
# fetches its result later. Results travel back as marker lines that
# the laptop hides from the terminal:
#   DSSA_FILE <name> <base64>   one per file
#   DSSA_STATUS <word>          finished | running | interrupted | none
#   DSSA_EXIT <code>
#
# Requires preflight.sh and journal.sh (and, for runner_start, the full engine). The
# process umask is never changed (package scripts depend on it); DSSA's
# own files are created private one by one.

_runner_dir() { printf '%s/runs/%s' "$(_tx_state_dir)" "$1"; }

# A panel's sealed password for the web UI's Secret Share link: kept outside
# the retained run folder and emitted once, by the initial Apply (or an
# owner's share request) only, then removed (Report and Resume never return
# it).
_runner_envelope() { printf '%s/envelopes/%s.enc' "$(_tx_state_dir)" "$1"; }

# The panel whose verified login this run published (aaPanel, CyberPanel),
# or nothing.
_runner_shared_panel() {
    jq -r 'first(.results[]? | select((.component == "aapanel" or .component == "cyberpanel")
                                      and .outcome == "installed" and (.access | type == "object"))
                | .component) // empty' "$1" 2>/dev/null
}

# Seal PANEL's stored password to PUBLIC_KEY into the plan's envelope.
_runner_seal() {
    local plan_id="$1" panel="$2" pub="$3" envelope
    envelope="$(_runner_envelope "$plan_id")"
    declare -F "${panel}_seal_password" >/dev/null || return 1
    (umask 077 && mkdir -p -- "${envelope%/*}") && chmod 700 -- "${envelope%/*}" &&
        [[ -d "${envelope%/*}" && ! -L "${envelope%/*}" ]] || return 1
    "${panel}_seal_password" "$pub" "$envelope" || true
}

_runner_emit() {
    # Usage: _runner_emit NAME FILE   (missing files are skipped)
    [[ -f "$2" && ! -L "$2" ]] || return 0
    printf 'DSSA_FILE %s %s\n' "$1" "$(base64 -w0 -- "$2")"
}

_runner_emit_all() {
    local plan_id="$1" run tx
    run="$(_runner_dir "$plan_id")"
    tx="$(_tx_dir "$plan_id")"
    _runner_emit summary.json "$run/summary.json"
    _runner_emit resume.json "$run/resume.json"
    _runner_emit run.log "$run/run.log"
    _runner_emit journal.jsonl "$tx/journal.jsonl"
    _runner_emit result.json "$tx/result.json"
    _runner_emit snapshot.json "$tx/snapshot.json"
}

_runner_retention() {
    local root dir
    # Staged bundles normally live for seconds; old ones are leftovers.
    find "$(_tx_state_dir)/stage" -mindepth 1 -maxdepth 1 -type f -name 'bundle.*' \
        -mtime +"$DSSA_TX_RETENTION_DAYS" -delete 2>/dev/null || true
    root="$(_tx_state_dir)/runs"
    [[ -d "$root" ]] || return 0
    while IFS= read -r dir; do
        [[ "$(basename -- "$dir")" =~ $DSSA_PLAN_ID_PATTERN && -f "$dir/summary.json" && ! -L "$dir" ]] || continue
        rm -rf -- "$dir"
    done < <(find "$root" -mindepth 1 -maxdepth 1 -type d -mtime +"$DSSA_TX_RETENTION_DAYS" 2>/dev/null)
}

# An envelope an interrupted Apply never delivered (its key is retired on the
# web UI side, so it can no longer be opened): removed after a day.
_runner_envelope_retention() {
    find "$(_tx_state_dir)/envelopes" -mindepth 1 -maxdepth 1 -type f -name '*.enc' \
        -mmin +1440 -delete 2>/dev/null || true
}

# Usage: runner_start PLAN_ID BUNDLE_PATH [PLAN_JSON DEFINITIONS_JSON]
# BUNDLE_PATH is this bundle's root-owned copy; it is moved into the run
# folder and run again there with the "run" argument. The plan and
# definitions decide which commands the run needs (4.39).
runner_start() {
    local plan_id="$1" bundle="$2" plan="${3:-}" definitions="${4:-}" state run pid rc

    _tx_require_privilege || return 2
    _tx_valid_plan_id "$plan_id" || return 2
    if ! dssa_require_commands apply "$plan" "$definitions" || ! _tx_check_state_dir; then
        rm -f -- "$bundle"
        printf 'DSSA_EXIT 2\n'
        return 2
    fi
    state="$(_tx_state_dir)"
    mkdir -p -- "$state/runs" && chmod 711 -- "$state" && chmod 700 -- "$state/runs" || return 2
    _runner_retention
    _runner_envelope_retention

    run="$(_runner_dir "$plan_id")"
    mkdir -m 700 -- "$run" 2>/dev/null || {
        rm -f -- "$bundle"
        _tx_fail "This plan has already been run on this server."
        printf 'DSSA_EXIT 2\n'
        return 2
    }
    mv -f -- "$bundle" "$run/bundle.sh" && chmod 600 -- "$run/bundle.sh" || return 2
    (umask 077 && : > "$run/run.log") || return 2

    # New session: a dropped SSH connection does not stop the run.
    setsid bash "$run/bundle.sh" run >> "$run/run.log" 2>&1 < /dev/null &
    pid=$!
    tail -n +1 -f --pid="$pid" -- "$run/run.log" 2>/dev/null
    wait "$pid"
    rc=$?
    # tail may stop before the last lines are read; nothing is lost, the
    # whole log travels back below.
    _runner_emit_all "$plan_id"
    # One shot: the sealed password goes back with this Apply only.
    _runner_emit panel-secret.enc "$(_runner_envelope "$plan_id")"
    rm -f -- "$(_runner_envelope "$plan_id")"
    # No summary means the run process died before finishing (for
    # example killed): its transaction is unfinished, not complete.
    if [[ -f "$run/summary.json" ]]; then
        printf 'DSSA_STATUS finished\n'
    else
        printf 'DSSA_STATUS interrupted\n'
        echo "The run stopped before finishing. Check it with report; undo it with resume-rollback." >&2
        rc=4  # needs review; never pass a signal code (>128) back to the laptop
    fi
    printf 'DSSA_EXIT %s\n' "$rc"
    return "$rc"
}

# Usage: runner_run PLAN_JSON DEFINITIONS_JSON   (inside the detached run)
runner_run() {
    local plan="$1" definitions="$2" templates="${3:-[]}" plan_id run summary rc
    plan_id="$(jq -r .plan_id <<< "$plan")"
    run="$(_runner_dir "$plan_id")"

    summary="$(apply_plan "$plan" "$definitions" "$templates")"
    rc=$?
    if ! jq -e 'type == "object"' <<< "${summary:-null}" >/dev/null 2>&1; then
        summary="$(jq -cn --arg p "$plan_id" --argjson rc "$rc" \
            '{schema_version: "1.0", plan_id: $p, status: "refused", exit_code: $rc, results: [],
              reason: "Refused before any change; see the run log."}')"
    fi
    (umask 077 && jq . <<< "$summary" > "$run/summary.json.tmp") &&
        mv -f -- "$run/summary.json.tmp" "$run/summary.json"
    sync -- "$run/summary.json" 2>/dev/null || true
    # A panel's verified login was published: encrypt its password for the
    # owner's Secret Share link. Any failure keeps the root-only file only.
    if [[ -n "${DSSA_SHARE_PUBKEY:-}" ]]; then
        local panel
        panel="$(_runner_shared_panel "$run/summary.json")"
        [[ -n "$panel" ]] && _runner_seal "$plan_id" "$panel" "$DSSA_SHARE_PUBKEY"
    fi
    return "$rc"
}

# Usage: runner_share PLAN_ID PUBLIC_KEY_PEM
# An owner's request for a new Secret Share link (the earlier one failed or
# expired): seal the panel's stored password again, from this plan's
# finished run only. The password is read, never changed (no rotation).
runner_share() {
    local plan_id="$1" pub="$2" run panel
    _tx_require_privilege || return 2
    _tx_valid_plan_id "$plan_id" || return 2
    dssa_require_commands report && _tx_check_state_dir || { printf 'DSSA_EXIT 2\n'; return 2; }
    run="$(_runner_dir "$plan_id")"
    if [[ -z "$pub" ]]; then
        echo "ERROR: No Secret Share key was sent; nothing was read." >&2
        printf 'DSSA_EXIT 2\n'; return 2
    fi
    if [[ ! -f "$run/summary.json" || -L "$run/summary.json" ]]; then
        echo "ERROR: This plan has no finished run on this server; nothing to share." >&2
        printf 'DSSA_EXIT 2\n'; return 2
    fi
    panel="$(_runner_shared_panel "$run/summary.json")"
    if [[ -z "$panel" ]]; then
        echo "ERROR: This run published no verified panel login; nothing to share." >&2
        printf 'DSSA_EXIT 2\n'; return 2
    fi
    rm -f -- "$(_runner_envelope "$plan_id")"
    _runner_seal "$plan_id" "$panel" "$pub"
    if [[ -f "$(_runner_envelope "$plan_id")" ]]; then
        _runner_emit panel-secret.enc "$(_runner_envelope "$plan_id")"
        rm -f -- "$(_runner_envelope "$plan_id")"
        printf 'DSSA_STATUS finished\n'
        printf 'DSSA_EXIT 0\n'
        return 0
    fi
    echo "ERROR: The stored $panel password could not be encrypted; it stays root-only on the server." >&2
    printf 'DSSA_EXIT 3\n'
    return 3
}

# Usage: runner_access PLAN_ID PUBLIC_KEY_PEM
# The owner's "Set up panel access" for a panel this plan installed whose
# access step did not run (or did not finish): run the panel's own access
# step on the installed panel, record the verified login in this run's
# summary and, with a public key, seal the panel password for the owner's
# Secret Share link. A stored DSSA password is reused, never rotated.
runner_access() {
    local plan_id="$1" pub="$2" run panel access tmp rc=0
    _tx_require_privilege || return 2
    _tx_valid_plan_id "$plan_id" || return 2
    dssa_require_commands report && _tx_check_state_dir || { printf 'DSSA_EXIT 2\n'; return 2; }
    run="$(_runner_dir "$plan_id")"
    if [[ ! -f "$run/summary.json" || -L "$run/summary.json" ]]; then
        echo "ERROR: This plan has no finished run on this server; nothing was changed." >&2
        printf 'DSSA_EXIT 2\n'; return 2
    fi
    panel="$(jq -r 'first(.results[]? | select((.component == "aapanel" or .component == "cyberpanel")
                                               and .outcome == "installed") | .component) // empty' \
                 "$run/summary.json" 2>/dev/null)"
    if [[ -z "$panel" ]] || ! declare -F "${panel}_configure_access" >/dev/null; then
        echo "ERROR: This run installed no panel whose access DSSA sets up; nothing was changed." >&2
        printf 'DSSA_EXIT 2\n'; return 2
    fi
    echo "Setting up $panel access on the installed panel." >&2
    "${panel}_configure_access" || rc=$?
    access="$("${panel}_published_access")"
    if [[ -z "$access" ]]; then
        echo "ERROR: $panel access could not be set up and verified (see above); no login was published." >&2
        printf 'DSSA_EXIT 3\n'; return 3
    fi
    tmp="$(umask 077 && mktemp -- "$run/.summary.XXXXXX")" || { printf 'DSSA_EXIT 2\n'; return 2; }
    if jq --arg p "$panel" --argjson a "$access" \
           '.results |= map(if .component == $p and .outcome == "installed" then . + {access: $a} else . end)' \
           "$run/summary.json" > "$tmp" && mv -f -T -- "$tmp" "$run/summary.json"; then
        echo "$panel: the verified login was added to this run's report" >&2
    else
        rm -f -- "$tmp"
        echo "ERROR: The run report could not be updated; the panel login is set on the server." >&2
        printf 'DSSA_EXIT 2\n'; return 2
    fi
    _runner_emit summary.json "$run/summary.json"
    if [[ -n "$pub" ]]; then
        rm -f -- "$(_runner_envelope "$plan_id")"
        _runner_seal "$plan_id" "$panel" "$pub"
        _runner_emit panel-secret.enc "$(_runner_envelope "$plan_id")"
        rm -f -- "$(_runner_envelope "$plan_id")"
    fi
    (( rc == 0 )) || echo "$panel: the access step reported a problem (see above), but the published login was verified" >&2
    printf 'DSSA_STATUS finished\n'
    printf 'DSSA_EXIT 0\n'
    return 0
}

# Usage: runner_report PLAN_ID
runner_report() {
    local plan_id="$1" run tx status
    _tx_require_privilege || return 2
    _tx_valid_plan_id "$plan_id" || return 2
    dssa_require_commands report && _tx_check_state_dir || { printf 'DSSA_EXIT 2\n'; return 2; }
    run="$(_runner_dir "$plan_id")"
    tx="$(_tx_dir "$plan_id")"

    if [[ -f "$run/summary.json" ]]; then
        status=finished
    elif [[ -d "$run" || -d "$tx" ]]; then
        # Running if the run lock is held; otherwise it was interrupted.
        if [[ -f "$(_tx_state_dir)/run.lock" ]] &&
           ! flock -n "$(_tx_state_dir)/run.lock" true 2>/dev/null; then
            status=running
        elif [[ -d "$tx" && ! -f "$tx/result.json" ]]; then
            status=interrupted
        else
            status=finished
        fi
    else
        status=none
    fi

    _runner_emit_all "$plan_id"
    printf 'DSSA_STATUS %s\n' "$status"
    printf 'DSSA_EXIT 0\n'
}

# Usage: runner_resume PLAN_ID MANAGER
runner_resume() {
    local plan_id="$1" manager="$2" run result rc
    _tx_require_privilege || return 2
    _tx_valid_plan_id "$plan_id" || return 2
    dssa_require_commands apply && _tx_check_state_dir || { printf 'DSSA_EXIT 2\n'; return 2; }
    result="$(resume_rollback "$plan_id" "$manager")"
    rc=$?
    run="$(_runner_dir "$plan_id")"
    if [[ $rc -eq 0 ]] && jq -e 'type == "object"' <<< "${result:-null}" >/dev/null 2>&1; then
        mkdir -p -m 700 -- "$run" &&
            (umask 077 && jq . <<< "$result" > "$run/resume.json")
        if jq -e 'all(.results[]; .outcome == "failed_rolled_back")' <<< "$result" >/dev/null; then
            rc=0
        else
            rc=4
        fi
    else
        rc=2
    fi
    _runner_emit_all "$plan_id"
    printf 'DSSA_STATUS %s\n' "$([[ $rc -eq 2 ]] && echo none || echo finished)"
    printf 'DSSA_EXIT %s\n' "$rc"
    return "$rc"
}
