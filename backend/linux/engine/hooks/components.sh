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
#   on a verified build only, set user aapanel (bt 6), a generated password
#   (bt 5) and entrance /aapanel (bt 28) through the vendor's stdin CLI, then
#   read every field back and wait for the panel's loopback HTTPS page. bt 8
#   (port, with vendor firewall changes) is never run, so the port stays the
#   one the vendor picked; once every check passes, that read-back port is
#   published with the entrance and username. The password stays in the
#   root-only /root/.dssa/aapanel-password (reused on a retry, never rotated)
#   and reaches bt 5 only as stdin from that file, in its own session (no
#   controlling terminal), with tracing off and all vendor output discarded.
#   A non-secret record goes to /root/.dssa/aapanel-access.json; apply copies
#   its published access (never the password) into the run summary
#   (aapanel_published_access).

DSSA_AAPANEL_USER=aapanel
DSSA_AAPANEL_ENTRANCE=/aapanel
DSSA_AAPANEL_READY_DEADLINE=60  # seconds to wait for the loopback page
DSSA_AAPANEL_READY_INTERVAL=2
DSSA_SHARE_SEAL_TIMEOUT=30      # seconds openssl may take to seal the password
DSSA_AAPANEL_UA='Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36'
# The exact text that identifies aaPanel's own page (case-sensitive),
# observed on every verified lab build (aaPanel 8.0.8). Empty refuses the run before any change.
DSSA_AAPANEL_PAGE_MARKER='<title>aaPanel Linux panel</title>'

# Verified builds, one per line:
#   "<os id> <version> <bt wrapper sha256> <tools.py sha256> <ops>"
# <version> must equal VERSION_ID exactly (an untested minor release never
# matches); <ops> is a comma list from 5,6,28 (8 is never run here).
# aaPanel 8.0.8 (see the interface document). Both active since 2026-11-28
# (Vivek's approval for each). Ubuntu 22.04 and 26.04, Debian 13 and
# Rocky 10.2 active since 2026-11-30 (Vivek's approval, after the adapter
# passed on each with the same aaPanel 8.0.8 hashes). AlmaLinux and Rocky
# plans also disclose the installer's SELinux and firewalld changes,
# accepted at approval.
_aapanel_verified_builds() {
    printf '%s\n' \
        "ubuntu 24.04 b38f62e70ee7a2ae2c1e0cb902af9f5f92c191223bece0594bf848bdc500b50e 23aefe9cfd041305c5a3b9c7caf3641ffc7d7012b5216c309a64e2280fc2acc1 5,6,28" \
        "almalinux 10.3 b38f62e70ee7a2ae2c1e0cb902af9f5f92c191223bece0594bf848bdc500b50e 23aefe9cfd041305c5a3b9c7caf3641ffc7d7012b5216c309a64e2280fc2acc1 5,6,28" \
        "ubuntu 22.04 b38f62e70ee7a2ae2c1e0cb902af9f5f92c191223bece0594bf848bdc500b50e 23aefe9cfd041305c5a3b9c7caf3641ffc7d7012b5216c309a64e2280fc2acc1 5,6,28" \
        "ubuntu 26.04 b38f62e70ee7a2ae2c1e0cb902af9f5f92c191223bece0594bf848bdc500b50e 23aefe9cfd041305c5a3b9c7caf3641ffc7d7012b5216c309a64e2280fc2acc1 5,6,28" \
        "debian 13 b38f62e70ee7a2ae2c1e0cb902af9f5f92c191223bece0594bf848bdc500b50e 23aefe9cfd041305c5a3b9c7caf3641ffc7d7012b5216c309a64e2280fc2acc1 5,6,28" \
        "rocky 10.2 b38f62e70ee7a2ae2c1e0cb902af9f5f92c191223bece0594bf848bdc500b50e 23aefe9cfd041305c5a3b9c7caf3641ffc7d7012b5216c309a64e2280fc2acc1 5,6,28"
}

_aapanel_panel_dir() { printf '%s\n' "${DSSA_ROOT:-}/www/server/panel"; }

# Sets AAPANEL_BT (the resolved, hash-verified wrapper, run by absolute
# path) and AAPANEL_OPS for an allowlisted OS and build; fails otherwise.
_aapanel_gate() {
    local bt tools wrapper_sha tools_sha os_id os_ver id ver a b ops line
    AAPANEL_BT="" AAPANEL_OPS=""
    os_id="$(. "${DSSA_ROOT:-}/etc/os-release" 2>/dev/null && printf '%s' "${ID:-}")"
    os_ver="$(. "${DSSA_ROOT:-}/etc/os-release" 2>/dev/null && printf '%s' "${VERSION_ID:-}")"
    [[ -n "$os_id" && -n "$os_ver" ]] || return 1
    bt="$(command -v bt 2>/dev/null)" || return 1
    bt="$(readlink -f -- "$bt")" && [[ "$bt" == /* && -f "$bt" && -x "$bt" ]] || return 1
    tools="$(_aapanel_panel_dir)/tools.py"
    [[ -f "$tools" && ! -L "$tools" ]] || return 1
    wrapper_sha="$(sha256sum -- "$bt" | awk '{print $1}')" || return 1
    tools_sha="$(sha256sum -- "$tools" | awk '{print $1}')" || return 1
    while read -r id ver a b ops; do
        [[ "$id" == "$os_id" && "$os_ver" == "$ver" ]] || continue
        [[ "$a" == "$wrapper_sha" && "$b" == "$tools_sha" ]] || continue
        # Only the operations this adapter supports.
        ops="$(tr ',' '\n' <<< "$ops" | grep -xE '5|6|28' | paste -sd, -)"
        [[ -n "$ops" ]] || return 1
        AAPANEL_BT="$bt" AAPANEL_OPS="$ops"
        return 0
    done < <(_aapanel_verified_builds)
    return 1
}

# One vendor operation: input on stdin, its own session (no controlling
# terminal), the verified wrapper by absolute path, all output discarded.
_aapanel_op() {
    setsid -w "$AAPANEL_BT" "$1" >/dev/null 2>&1
}

# Read-back of one non-secret field file. Fails closed: a symlink, a
# non-regular or oversized file, any byte other than printable ASCII and a
# newline (bash would silently drop a NUL), more than one line, or a value
# outside $2 (an extended regex) is unreadable, never a match.
_aapanel_read_field() {
    local file="$(_aapanel_panel_dir)/data/$1" re="$2" size other
    local -a lines=()
    [[ -f "$file" && ! -L "$file" ]] || return 1
    size="$(stat -c %s -- "$file" 2>/dev/null)" && (( size <= 128 )) || return 1
    other="$(LC_ALL=C tr -d '\040-\176\n' < "$file" | wc -c)" && [[ "$other" == 0 ]] || return 1
    mapfile -t lines < "$file" || return 1
    (( ${#lines[@]} == 1 )) && [[ "${lines[0]}" =~ $re ]] || return 1
    printf '%s\n' "${lines[0]}"
}

# users.username for id 1 from data/default.db, opened read-only
# (SQLite mode=ro). Fails closed on a missing or linked database, a missing
# table or row, NULL or an unexpected value.
_aapanel_read_username() {
    local db
    db="$(_aapanel_panel_dir)/data/default.db"
    [[ -f "$db" && ! -L "$db" ]] || return 1
    command -v python3 >/dev/null 2>&1 || return 1
    python3 -I - "$db" <<'PY'
import re, sqlite3, sys, urllib.parse
try:
    c = sqlite3.connect("file:%s?mode=ro" % urllib.parse.quote(sys.argv[1]), uri=True)
    rows = c.execute("SELECT username FROM users WHERE id = 1").fetchall()
    c.close()
except Exception:
    sys.exit(1)
if len(rows) != 1 or not isinstance(rows[0][0], str) or not re.fullmatch(r"[A-Za-z0-9_.,]{3,64}", rows[0][0]):
    sys.exit(1)
print(rows[0][0])
PY
}

# One direct loopback request: prints the HTTP code, curl's exit status and
# whether the body holds the aaPanel page marker (yes/no). No curl config
# file (-q), no proxy (environment cleared, --noproxy), only the expected
# scheme, no redirects. The body goes to a private file that is removed.
# The panel answers non-browser clients with a plain 404 (lab observation).
_aapanel_probe() {
    local url="$1" dir="$2" scheme="${1%%://*}" body code rc marker=no
    body="$(umask 077 && mktemp -- "$dir/.aapanel-probe.XXXXXX")" || return 1
    code="$(env -u http_proxy -u https_proxy -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY -u all_proxy \
                -u NO_PROXY -u no_proxy -u CURL_HOME \
            curl -q -sk --noproxy '*' --proto "=$scheme" --max-redirs 0 --max-time 5 -A "$DSSA_AAPANEL_UA" \
                 -o "$body" -w '%{http_code}' -- "$url" 2>/dev/null)"
    rc=$?
    [[ "$code" =~ ^[0-9]{3}$ ]] || code=000
    [[ -n "$DSSA_AAPANEL_PAGE_MARKER" ]] && grep -qF -- "$DSSA_AAPANEL_PAGE_MARKER" "$body" 2>/dev/null && marker=yes
    rm -f -- "$body"
    printf '%s %s %s\n' "$code" "$rc" "$marker"
}

# Wait for the aaPanel page (a complete transfer, HTTP 200, the page
# marker, no redirect) on the read-back port and entrance, within the deadline.
_aapanel_ready() {
    local scheme="$1" port="$2" path="$3" dir="$4" code rc marker start=$SECONDS
    if [[ -z "$DSSA_AAPANEL_PAGE_MARKER" ]]; then
        echo "aapanel: no observed aaPanel page marker is recorded yet; the page cannot be verified" >&2
        return 1
    fi
    while :; do
        read -r code rc marker <<< "$(_aapanel_probe "$scheme://127.0.0.1:$port$path" "$dir")"
        [[ "$rc" == 0 && "$code" == 200 && "$marker" == yes ]] && return 0
        (( SECONDS - start >= DSSA_AAPANEL_READY_DEADLINE )) && {
            echo "aapanel: no aaPanel page on loopback within ${DSSA_AAPANEL_READY_DEADLINE}s (last HTTP $code, curl status $rc, aaPanel page: $marker)" >&2
            return 1
        }
        sleep "$DSSA_AAPANEL_READY_INTERVAL"
    done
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

# The non-secret access record. $1-$4: verified flags (true/false) for the
# port read-back (the vendor-selected port), entrance, username and loopback
# HTTPS page; $5: the read-back port (empty when unreadable). The password is
# never verified here: a page response cannot prove it.
_aapanel_access_record() {
    jq -cn --argjson port "$1" --argjson entrance "$2" --argjson user "$3" --argjson ready "$4" \
        --arg n "${5:-}" --arg u "$DSSA_AAPANEL_USER" --arg e "$DSSA_AAPANEL_ENTRANCE" '
        ($port and ($n | test("^[1-9][0-9]{0,4}$")) and (($n | tonumber? // 0) <= 65535)) as $port
        | {verified: {port: $port, entrance: $entrance, username: $user, endpoint: $ready, password: false},
         password_file: "/root/.dssa/aapanel-password",
         note: "The password was submitted on stdin; only a login can confirm it."}
        + if $port and $entrance and $user and $ready
          then {published: true, access: {scheme: "https", port: ($n | tonumber), path: $e, username: $u}}
          else {published: false,
                withheld: [if $port | not then "port" else empty end,
                           if $entrance | not then "entrance" else empty end,
                           if $user | not then "username" else empty end,
                           if $ready | not then "endpoint" else empty end]}
          end'
}

# Written through a fresh private temporary file, then renamed.
_aapanel_write_record() {
    local dir="$1" record="$2" tmp
    [[ -n "$record" ]] || return 1
    tmp="$(umask 077 && mktemp -- "$dir/.aapanel-access.XXXXXX")" || return 1
    printf '%s\n' "$record" > "$tmp" && mv -f -T -- "$tmp" "$dir/aapanel-access.json" || { rm -f -- "$tmp"; return 1; }
}

# Remove a stale access record (never a folder in its place).
_aapanel_clear_record() {
    local rec="$1/aapanel-access.json"
    [[ -e "$rec" || -L "$rec" ]] || return 0
    [[ -d "$rec" && ! -L "$rec" ]] && return 1
    rm -f -- "$rec"
}

aapanel_configure_access() {
    local -
    set +x
    local AAPANEL_BT AAPANEL_OPS dir file password port entrance username record scheme
    dir="${DSSA_ROOT:-}/root/.dssa"
    file="$dir/aapanel-password"
    if ! _aapanel_gate; then
        # No earlier published details may outlive a gate miss.
        if [[ -e "$dir/aapanel-access.json" || -L "$dir/aapanel-access.json" ]]; then
            _aapanel_safe_dir "$dir" && _aapanel_clear_record "$dir" ||
                { echo "aapanel: cannot clear a stale access record; refusing" >&2; return 1; }
            echo "aapanel: cleared a stale access record" >&2
        fi
        echo "aapanel: access setup skipped: this OS and aaPanel build are not verified for DSSA; access details withheld" >&2
        return 0
    fi
    # The page cannot be verified without its marker: refuse before any
    # password is created or any setter runs.
    if [[ -z "$DSSA_AAPANEL_PAGE_MARKER" ]]; then
        echo "aapanel: no observed aaPanel page marker is recorded; refusing before any change" >&2
        return 1
    fi
    _aapanel_safe_dir "$dir" || { echo "aapanel: /root/.dssa is not a private folder of this user; refusing" >&2; return 1; }
    _aapanel_clear_record "$dir" || { echo "aapanel: the access record path is a folder; refusing" >&2; return 1; }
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

    if [[ ",$AAPANEL_OPS," == *",6,"* ]]; then
        printf '%s\n' "$DSSA_AAPANEL_USER" | _aapanel_op 6 || { echo "aapanel: setting the username failed" >&2; return 1; }
    fi
    if [[ ",$AAPANEL_OPS," == *",5,"* ]]; then
        _aapanel_op 5 < "$file" || { echo "aapanel: setting the password failed" >&2; return 1; }
    fi
    if [[ ",$AAPANEL_OPS," == *",28,"* ]]; then
        printf '%s\n' "$DSSA_AAPANEL_ENTRANCE" | _aapanel_op 28 || { echo "aapanel: setting the entrance failed" >&2; return 1; }
    fi

    # A refusal can exit 0: only a well-formed, matching read-back counts.
    local port_ok=false entrance_ok=false user_ok=false ready=false failed=false
    # Decimal only: a leading zero (octal in bash arithmetic) is malformed.
    if port="$(_aapanel_read_field port.pl '^[1-9][0-9]{0,4}$')" && (( 10#$port <= 65535 )); then
        port_ok=true
        echo "aapanel: the panel uses its vendor-selected port (bt 8 is not run)" >&2
    else
        port=""; failed=true
        echo "aapanel: port read-back is missing or malformed" >&2
    fi
    if entrance="$(_aapanel_read_field admin_path.pl '^/[A-Za-z0-9_-]{1,64}$')" && [[ "$entrance" == "$DSSA_AAPANEL_ENTRANCE" ]]; then
        entrance_ok=true
    else
        [[ ",$AAPANEL_OPS," == *",28,"* ]] && failed=true
        echo "aapanel: entrance read-back does not show $DSSA_AAPANEL_ENTRANCE" >&2
    fi
    entrance=""
    if username="$(_aapanel_read_username)" && [[ "$username" == "$DSSA_AAPANEL_USER" ]]; then
        user_ok=true
    else
        [[ ",$AAPANEL_OPS," == *",6,"* ]] && failed=true
        echo "aapanel: username read-back does not show $DSSA_AAPANEL_USER" >&2
    fi
    username=""
    if [[ -n "$port" && "$entrance_ok" == true ]]; then
        scheme=http; [[ -e "$(_aapanel_panel_dir)/data/ssl.pl" ]] && scheme=https
        if _aapanel_ready "$scheme" "$port" "$DSSA_AAPANEL_ENTRANCE" "$dir"; then
            echo "aapanel: the panel page answers on loopback ($scheme)" >&2
            # Only an HTTPS login is published.
            if [[ "$scheme" == https ]]; then ready=true
            else echo "aapanel: the panel does not use HTTPS; access details withheld" >&2; fi
        else failed=true; fi
    fi
    record="$(_aapanel_access_record "$port_ok" "$entrance_ok" "$user_ok" "$ready" "$port")" &&
        _aapanel_write_record "$dir" "$record" || { echo "aapanel: cannot write the access record" >&2; return 1; }
    [[ "$ready" == true && "$user_ok" == true && "$port_ok" == true ]] ||
        echo "aapanel: access details withheld until every check passes" >&2
    echo "aapanel: the password is set but unconfirmed until a login" >&2
    [[ "$failed" == false ]]
}

# The access details to copy into the run summary: the published, verified
# HTTPS login only (scheme, port, entrance and username), or nothing. The
# record must be a small regular file; the password file is never read.
aapanel_published_access() {
    local rec="${DSSA_ROOT:-}/root/.dssa/aapanel-access.json" size
    [[ -f "$rec" && ! -L "$rec" ]] || return 0
    size="$(stat -c %s -- "$rec" 2>/dev/null)" && (( size <= 4096 )) || return 0
    jq -ces --arg u "$DSSA_AAPANEL_USER" --arg e "$DSSA_AAPANEL_ENTRANCE" '
        select(length == 1) | .[0]
        | select(type == "object" and .published == true
               and .verified.port == true and .verified.entrance == true
               and .verified.username == true and .verified.endpoint == true)
        | .access
        | select(type == "object" and .scheme == "https" and .path == $e and .username == $u
                 and (.port | type == "number" and . == floor and . >= 1 and . <= 65535))
        | {scheme, port, path, username}' "$rec" 2>/dev/null || true
}

# aapanel_seal_password PUBLIC_KEY_PEM OUT: encrypt the root-only password
# to the web UI's one-use public key (RSA-OAEP-SHA256) for the owner's Secret
# Share link. The password reaches openssl only on stdin; tracing is off.
# Never fails the run: without openssl or on any error the root-only file
# stays the only copy. It never changes the password (no rotation).
aapanel_seal_password() {
    _dssa_seal_password_file "$1" "$2" "${DSSA_ROOT:-}/root/.dssa/aapanel-password" aapanel
}

# _dssa_seal_password_file PUBLIC_KEY_PEM OUT PASSWORD_FILE LABEL: the shared
# sealing step for a panel's stored password (aaPanel, CyberPanel).
_dssa_seal_password_file() {
    local -
    set +x
    local pub="$1" out="$2" file="$3" label="$4" keyfile tmp
    [[ -n "$pub" ]] || return 0
    command -v openssl >/dev/null 2>&1 && command -v timeout >/dev/null 2>&1 ||
        { echo "$label: openssl or timeout is missing; no Secret Share link (the password stays in the root-only file)" >&2; return 0; }
    _aapanel_safe_secret "$file" ||
        { echo "$label: the stored password file is unsafe; no Secret Share link" >&2; return 0; }
    rm -f -- "$out"
    keyfile="$(umask 077 && mktemp -- "$out.key.XXXXXX")" || return 0
    tmp="$(umask 077 && mktemp -- "$out.XXXXXX")" || { rm -f -- "$keyfile"; return 0; }
    printf '%s\n' "$pub" > "$keyfile"
    # Bounded: a stalled openssl is stopped, and the run carries on.
    if tr -d '\r\n' < "$file" | timeout -k 5 "$DSSA_SHARE_SEAL_TIMEOUT" openssl pkeyutl -encrypt -pubin -inkey "$keyfile" \
            -pkeyopt rsa_padding_mode:oaep -pkeyopt rsa_oaep_md:sha256 -pkeyopt rsa_mgf1_md:sha256 \
            -out "$tmp" >/dev/null 2>&1 && [[ -s "$tmp" ]]; then
        mv -f -T -- "$tmp" "$out"
        echo "$label: the password was encrypted for the owner's Secret Share link" >&2
    else
        rm -f -- "$tmp"
        echo "$label: could not encrypt the password for Secret Share; the root-only file stays the fallback" >&2
    fi
    rm -f -- "$keyfile"
    return 0
}
