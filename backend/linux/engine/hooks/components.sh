#!/usr/bin/env bash

# Hooks for the components phase. Only names registered in DSSA_HOOKS can
# be called, and only when a definition declares them.
#
#   postgresql_initdb       setup (a step): create the EL database cluster
#                           once; /var/lib/pgsql/data is in created_paths
#   verify_firewall_active  verify (read-only): firewall on, SSH allowed
#   verify_swap_active      verify (read-only): swap is in use
#   verify_php_fpm          verify (read-only): a php*-fpm unit is active
#                           (Debian/Ubuntu name it by version, e.g. php8.3-fpm)
#   opensearch_admin_password  setup (a step, before install): OpenSearch 3
#                           needs an initial admin password to install. A
#                           random one is stored root-only in
#                           /root/.dssa/opensearch-initial-admin-password and
#                           given to the install; never printed or logged.
#   postfix_local_only      setup (a step, before install, apt only): answer
#                           Postfix's installer question with "Local only",
#                           so it listens on localhost (no config file edited)

DSSA_HOOKS="${DSSA_HOOKS:- }postgresql_initdb verify_firewall_active verify_swap_active verify_php_fpm postfix_local_only opensearch_admin_password "
DSSA_HOOKS+="verify_panel_aapanel verify_panel_cyberpanel verify_panel_hestia verify_panel_cloudpanel "
DSSA_HOOKS+="verify_panel_cpanel verify_panel_plesk verify_panel_directadmin "
DSSA_HOOKS+="aapanel_configure_access "

# EL's postgresql-server ships without a cluster; the service cannot start
# until one exists. Debian/Ubuntu create theirs in the package.
postgresql_initdb() {
    local data="${DSSA_ROOT:-}/var/lib/pgsql/data"
    if [[ -f "$data/PG_VERSION" ]]; then
        echo "postgresql: cluster already exists; nothing to do" >&2
        return 0
    fi
    command -v postgresql-setup >/dev/null 2>&1 || { echo "postgresql: postgresql-setup not found" >&2; return 1; }
    postgresql-setup --initdb >&2
}

verify_firewall_active() {
    local port
    if [[ "${DSSA_MANAGER:-$(select_package_manager 2>/dev/null)}" == apt ]]; then
        ufw status 2>/dev/null | grep -q '^Status: active' || { echo "ufw: not active" >&2; return 1; }
        for port in $(_tx_ssh_ports 2>/dev/null); do
            ufw status 2>/dev/null | grep -Eq "^${port}/tcp +ALLOW" ||
                { echo "ufw: SSH port $port is not allowed" >&2; return 1; }
        done
        echo "ufw: active, SSH allowed" >&2
    else
        [[ "$(firewall-cmd --state 2>/dev/null)" == running ]] || { echo "firewalld: not running" >&2; return 1; }
        echo "firewalld: running" >&2
    fi
}

verify_swap_active() {
    [[ "$(dssa_swap_active)" == true ]] || { echo "swap: none active" >&2; return 1; }
    echo "swap: active" >&2
}

verify_php_fpm() {
    local unit
    unit="$(systemctl list-units --type=service --state=active --no-legend --plain 'php*-fpm.service' 2>/dev/null |
            awk '{print $1}' | head -1)"
    [[ -n "$unit" ]] || { echo "php-fpm: no active php*-fpm unit" >&2; return 1; }
    echo "php-fpm: $unit active" >&2
}

postfix_local_only() {
    local name
    name="$(hostname -f 2>/dev/null || hostname)"
    [[ "$name" =~ ^[A-Za-z0-9.-]+$ ]] || { echo "postfix: unusable host name" >&2; return 1; }
    printf '%s\n' "postfix postfix/main_mailer_type select Local only" \
                   "postfix postfix/mailname string $name" | debconf-set-selections
}

opensearch_admin_password() {
    local dir file password
    dir="${DSSA_ROOT:-}/root/.dssa"
    file="$dir/opensearch-initial-admin-password"
    (umask 077 && mkdir -p -- "$dir") || return 1
    if [[ ! -s "$file" ]]; then
        # Letters and digits, then one of each class OpenSearch requires.
        password="$(LC_ALL=C tr -dc 'A-Za-z0-9' < /dev/urandom | head -c 24)Aa1-"
        (( ${#password} == 28 )) || { echo "opensearch: could not generate a password" >&2; return 1; }
        (umask 077 && printf '%s\n' "$password" > "$file") || return 1
    fi
    OPENSEARCH_INITIAL_ADMIN_PASSWORD="$(head -1 -- "$file")"
    export OPENSEARCH_INITIAL_ADMIN_PASSWORD
    echo "opensearch: initial admin password stored root-only in /root/.dssa/opensearch-initial-admin-password" >&2
}

# Panels (4.48): read-only, the panel's own folder is there (the same
# paths discover_panels reports).
_dssa_verify_panel() {
    local panel="$1"
    if discover_panels 2>/dev/null | jq -e --arg p "$panel" '.panels | index($p) != null' >/dev/null; then
        echo "$panel: installed" >&2
    else
        echo "$panel: not found" >&2
        return 1
    fi
}
verify_panel_aapanel() { _dssa_verify_panel aapanel; }
verify_panel_cyberpanel() { _dssa_verify_panel cyberpanel; }
verify_panel_hestia() { _dssa_verify_panel hestia; }
verify_panel_cloudpanel() { _dssa_verify_panel cloudpanel; }
verify_panel_cpanel() { _dssa_verify_panel cpanel; }
verify_panel_plesk() { _dssa_verify_panel plesk; }
verify_panel_directadmin() { _dssa_verify_panel directadmin; }

# --- aaPanel access (docs/design/aapanel-vendor-interface.md) ---------------------
#
# aapanel_configure_access  setup (a step, after the vendor installer):
#   set user aapanel, a generated password, entrance /aapanel and port 8083
#   through the vendor's stdin CLI (bt 6, 5, 28, 8), then read port and
#   entrance back. Disabled unless the installed bt wrapper and tools.py
#   match a verified build below. The password stays in the root-only
#   /root/.dssa/aapanel-password (reused on a retry, never rotated); it is
#   fed to bt 5 as stdin from that file, never through argv or the
#   environment, and all vendor output is discarded (bt 5 prints it).
#   Access details are published only when every required field is
#   verified; a non-secret record goes to /root/.dssa/aapanel-access.json.

DSSA_AAPANEL_USER=aapanel
DSSA_AAPANEL_ENTRANCE=/aapanel
DSSA_AAPANEL_PORT=8083

# Verified builds, one per line: "<bt wrapper sha256> <tools.py sha256> <ops>",
# ops a comma list of the bt operations proven on that build (5,6,28 and,
# only once its firewall changes are approved, 8). Empty: no build has been
# verified on a DSSA lab VM yet, so the setter never runs.
_aapanel_verified_builds() { :; }

_aapanel_panel_dir() { printf '%s\n' "${DSSA_ROOT:-}/www/server/panel"; }

# The ops allowed for the installed build, or nothing (gate closed).
_aapanel_allowed_ops() {
    local bt tools wrapper_sha tools_sha a b ops
    bt="$(command -v bt 2>/dev/null)" || return 1
    bt="$(readlink -f -- "$bt")" && [[ -f "$bt" ]] || return 1
    tools="$(_aapanel_panel_dir)/tools.py"
    [[ -f "$tools" && ! -L "$tools" ]] || return 1
    wrapper_sha="$(sha256sum -- "$bt" | awk '{print $1}')" || return 1
    tools_sha="$(sha256sum -- "$tools" | awk '{print $1}')" || return 1
    while read -r a b ops; do
        [[ "$a" == "$wrapper_sha" && "$b" == "$tools_sha" && -n "$ops" ]] && { printf '%s\n' "$ops"; return 0; }
    done < <(_aapanel_verified_builds)
    return 1
}

# One vendor operation with its input on stdin (no PTY); both output
# streams are discarded so a printed secret never reaches DSSA.
_aapanel_op() {
    local op="$1"
    bt "$op" >/dev/null 2>&1
}

# Read-back of one non-secret field file. Fails closed: a symlink, a
# non-regular or oversized file, more than one line, or a value outside
# $2 (an extended regex) is unreadable, never a match.
_aapanel_read_field() {
    local file="$(_aapanel_panel_dir)/data/$1" re="$2" size
    local -a lines=()
    [[ -f "$file" && ! -L "$file" ]] || return 1
    size="$(stat -c %s -- "$file" 2>/dev/null)" && (( size <= 128 )) || return 1
    mapfile -t lines < "$file" || return 1
    (( ${#lines[@]} == 1 )) && [[ "${lines[0]}" =~ $re ]] || return 1
    printf '%s\n' "${lines[0]}"
}

# Owner, mode and link count of a path, or nothing.
_aapanel_stat() { stat -c '%u %a %h' -- "$1" 2>/dev/null; }

# The root-only folder: a real directory owned by this user (root on a
# server) with no group or other access. Refused, not repaired, otherwise.
_aapanel_safe_dir() {
    local dir="$1" uid mode links
    [[ -e "$dir" || -L "$dir" ]] || (umask 077 && mkdir -- "$dir") || return 1
    [[ -d "$dir" && ! -L "$dir" ]] || return 1
    read -r uid mode links <<< "$(_aapanel_stat "$dir")" || return 1
    [[ "$uid" == "$(id -u)" ]] && (( (8#$mode & 8#077) == 0 ))
}

# An existing password file is used only if it is a regular file owned by
# this user, mode 0600 or 0400, with one link, holding exactly one
# 24-character letters-and-digits line. Anything else is refused: never
# rewritten, so a password the panel may already use is never rotated.
_aapanel_safe_secret() {
    local file="$1" uid mode links size line
    local -a lines=()
    [[ -f "$file" && ! -L "$file" ]] || return 1
    read -r uid mode links <<< "$(_aapanel_stat "$file")" || return 1
    [[ "$uid" == "$(id -u)" && "$links" == 1 && ( "$mode" == 600 || "$mode" == 400 ) ]] || return 1
    size="$(stat -c %s -- "$file" 2>/dev/null)" && (( size == 25 )) || return 1
    mapfile -t lines < "$file" || return 1
    (( ${#lines[@]} == 1 )) || return 1
    line="${lines[0]}"
    [[ "$line" =~ ^[A-Za-z0-9]{24}$ ]] || { line=""; return 1; }
    line=""
}

# The non-secret access record: published only when port, entrance and
# username are all verified. $1-$3: verified flags (true/false).
_aapanel_access_record() {
    jq -cn --argjson port "$1" --argjson entrance "$2" --argjson user "$3" \
        --arg u "$DSSA_AAPANEL_USER" --arg e "$DSSA_AAPANEL_ENTRANCE" --argjson p "$DSSA_AAPANEL_PORT" '
        {verified: {port: $port, entrance: $entrance, username: $user},
         password_file: "/root/.dssa/aapanel-password"}
        + if $port and $entrance and $user
          then {published: true, access: {port: $p, path: $e, username: $u}}
          else {published: false,
                withheld: [if $port | not then "port" else empty end,
                           if $entrance | not then "entrance" else empty end,
                           if $user | not then "username" else empty end]}
          end'
}

# Written through a fresh private temporary file, then renamed.
_aapanel_write_record() {
    local dir="$1" record="$2" tmp
    [[ -n "$record" ]] || return 1
    tmp="$(umask 077 && mktemp -- "$dir/.aapanel-access.XXXXXX")" || return 1
    printf '%s\n' "$record" > "$tmp" && mv -f -T -- "$tmp" "$dir/aapanel-access.json" || { rm -f -- "$tmp"; return 1; }
}

# Note: conflicts.tcp_ports gains 8083 only when a verified build allows
# operation 8 (DSSA does not claim the port before then).
aapanel_configure_access() {
    local -
    set +x
    local ops dir file password port entrance record
    if ! ops="$(_aapanel_allowed_ops)"; then
        echo "aapanel: access setup skipped: this aaPanel build is not verified for DSSA; access details withheld" >&2
        return 0
    fi
    dir="${DSSA_ROOT:-}/root/.dssa"
    file="$dir/aapanel-password"
    _aapanel_safe_dir "$dir" || { echo "aapanel: /root/.dssa is not a private folder of this user; refusing" >&2; return 1; }
    # A stale record must never outlive a new attempt.
    if [[ -e "$dir/aapanel-access.json" || -L "$dir/aapanel-access.json" ]]; then
        [[ -d "$dir/aapanel-access.json" && ! -L "$dir/aapanel-access.json" ]] &&
            { echo "aapanel: the access record path is a folder; refusing" >&2; return 1; }
        rm -f -- "$dir/aapanel-access.json" || return 1
    fi
    if [[ -e "$file" || -L "$file" ]]; then
        _aapanel_safe_secret "$file" ||
            { echo "aapanel: the stored password file is unsafe or malformed; refusing (repair it on the server)" >&2; return 1; }
        echo "aapanel: reusing the stored password in /root/.dssa/aapanel-password" >&2
    else
        password="$(LC_ALL=C tr -dc 'A-Za-z0-9' < /dev/urandom | head -c 24)"
        (( ${#password} == 24 )) || { password=""; echo "aapanel: could not generate a password" >&2; return 1; }
        # noclobber: O_EXCL, so a path that appeared meanwhile is never followed.
        (umask 077 && set -C && printf '%s\n' "$password" > "$file") ||
            { password=""; echo "aapanel: cannot store the password" >&2; return 1; }
        password=""
        _aapanel_safe_secret "$file" || { echo "aapanel: the new password file failed its check; refusing" >&2; return 1; }
        echo "aapanel: generated a password, stored root-only in /root/.dssa/aapanel-password" >&2
    fi

    if [[ ",$ops," == *",6,"* ]]; then
        printf '%s\n' "$DSSA_AAPANEL_USER" | _aapanel_op 6 || { echo "aapanel: setting the username failed" >&2; return 1; }
    fi
    if [[ ",$ops," == *",5,"* ]]; then
        _aapanel_op 5 < "$file" || { echo "aapanel: setting the password failed" >&2; return 1; }
    fi
    if [[ ",$ops," == *",28,"* ]]; then
        printf '%s\n' "$DSSA_AAPANEL_ENTRANCE" | _aapanel_op 28 || { echo "aapanel: setting the entrance failed" >&2; return 1; }
    fi
    if [[ ",$ops," == *",8,"* ]]; then
        printf '%s\n' "$DSSA_AAPANEL_PORT" | _aapanel_op 8 || { echo "aapanel: setting the port failed" >&2; return 1; }
    fi

    # A refusal can exit 0: only a well-formed, matching read-back counts.
    local port_ok=false entrance_ok=false
    if port="$(_aapanel_read_field port.pl '^[0-9]{1,5}$')"; then
        [[ "$port" == "$DSSA_AAPANEL_PORT" ]] && port_ok=true ||
            echo "aapanel: port read-back does not show $DSSA_AAPANEL_PORT" >&2
    else
        echo "aapanel: port read-back is missing or malformed" >&2
    fi
    if entrance="$(_aapanel_read_field admin_path.pl '^/[A-Za-z0-9_-]{1,64}$')"; then
        [[ "$entrance" == "$DSSA_AAPANEL_ENTRANCE" ]] && entrance_ok=true ||
            echo "aapanel: entrance read-back does not show $DSSA_AAPANEL_ENTRANCE" >&2
    else
        echo "aapanel: entrance read-back is missing or malformed" >&2
    fi
    # No supported read-only username getter is known: never verified yet.
    record="$(_aapanel_access_record "$port_ok" "$entrance_ok" false)" &&
        _aapanel_write_record "$dir" "$record" || { echo "aapanel: cannot write the access record" >&2; return 1; }
    echo "aapanel: username has no read-only check yet; access details withheld" >&2
    # A requested field that did not take is a failed configuration.
    if [[ ",$ops," == *",28,"* && "$entrance_ok" != true ]] || [[ ",$ops," == *",8,"* && "$port_ok" != true ]]; then
        return 1
    fi
    return 0
}
