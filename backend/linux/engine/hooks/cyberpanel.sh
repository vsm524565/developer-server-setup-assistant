#!/usr/bin/env bash

# CyberPanel access (2026-12-01): the owner's panel login through the DSSA
# report, the password through a Secret Share link (docs/design/panels.md).
#
# cyberpanel_configure_access  setup (a step, after the vendor installer):
#   1. the administrator "admin" must exist in CyberPanel's own database
#      (read with the panel's Python and Django models). A lab install on
#      AlmaLinux 10.3 (plan 35577928) finished without one, and its sign-in
#      said "Administrator matching query does not exist.": no password
#      reset can fix that, so DSSA withholds access and fails the step;
#   2. a generated password, root-only in /root/.dssa/cyberpanel-password
#      (reused on a retry, never rotated), is set through the vendor's
#      adminPass.py: with --password-file where the panel has it, else the
#      same vendor functions (hash_password, generateToken) reading that
#      file. The password is never on a command line or in any output;
#   3. a real sign-in on https://127.0.0.1:8090/verifyLogin (CSRF cookie and
#      header, the password only on curl's stdin) must answer loginStatus 1;
#   4. only then is the login published in the non-secret record
#      /root/.dssa/cyberpanel-access.json (scheme, port 8090, path, user).

DSSA_HOOKS="${DSSA_HOOKS:- }cyberpanel_configure_access "

DSSA_CYBERPANEL_USER=admin
DSSA_CYBERPANEL_PORT=8090
DSSA_CYBERPANEL_HOME=/usr/local/CyberCP
DSSA_CYBERPANEL_LOGIN_DEADLINE=120  # seconds for the panel to accept the sign-in
DSSA_CYBERPANEL_LOGIN_INTERVAL=5

_cyberpanel_home() { printf '%s%s\n' "${DSSA_ROOT:-}" "$DSSA_CYBERPANEL_HOME"; }
_cyberpanel_dir() { printf '%s/root/.dssa\n' "${DSSA_ROOT:-}"; }

# The panel's own Python on a fixed script (stdin), in its folder, with
# Django set up; extra arguments are file paths, never secrets. Prints the
# script's output; vendor diagnostics are discarded.
_cyberpanel_django() {
    local script="$1" home py
    shift
    home="$(_cyberpanel_home)"
    py="$home/bin/python"
    [[ -f "$py" && -x "$py" && ! -L "$home" ]] || return 3
    ( cd -- "$home" && env -u PYTHONPATH -u PYTHONHOME -u PYTHONSTARTUP DJANGO_SETTINGS_MODULE=CyberCP.settings \
          "$py" - "$@" 2>/dev/null <<< "$script" )
}

_CYBERPANEL_ADMIN_STATE='
import os, sys
sys.path.insert(0, os.getcwd())
import django
django.setup()
from loginSystem.models import Administrator
print("admins=%d admin=%d" % (Administrator.objects.count(),
      1 if Administrator.objects.filter(userName="admin").exists() else 0))
'

# What adminPass.py does for an existing "admin", for panels whose script
# only takes --password: the password comes from the file named in argv[1].
_CYBERPANEL_SET_FROM_FILE='
import os, sys
sys.path.insert(0, os.getcwd())
import django
django.setup()
from loginSystem.models import Administrator
from plogical import hashPassword
with open(sys.argv[1], encoding="utf-8") as source:
    password = source.readline().rstrip("\r\n")
if not password:
    sys.exit(2)
admin = Administrator.objects.get(userName="admin")
admin.password = hashPassword.hash_password(password)
admin.token = hashPassword.generateToken("admin", password)
admin.save()
print("set")
'

# "yes" when the administrator exists, "no" when the panel has none (or
# none named admin), nothing when the database cannot be read.
_cyberpanel_admin_exists() {
    local out
    out="$(_cyberpanel_django "$_CYBERPANEL_ADMIN_STATE")" || return 1
    [[ "$out" =~ ^admins=([0-9]+)\ admin=([01])$ ]] || return 1
    [[ "${BASH_REMATCH[2]}" == 1 ]] && echo yes || echo no
}

# Set the stored password through the vendor's mechanism (no output kept).
_cyberpanel_set_password() {
    local file="$1" home script
    home="$(_cyberpanel_home)"
    script="$home/plogical/adminPass.py"
    if [[ -f "$script" && ! -L "$script" ]] && grep -q -- '--password-file' "$script"; then
        ( cd -- "$home" && env -u PYTHONPATH -u PYTHONHOME -u PYTHONSTARTUP \
              "$home/bin/python" "$script" --password-file "$file" >/dev/null 2>&1 < /dev/null )
    else
        [[ "$(_cyberpanel_django "$_CYBERPANEL_SET_FROM_FILE" "$file")" == set ]]
    fi
}

# One sign-in on loopback: the CSRF cookie from the sign-in page, then
# POST /verifyLogin with the password read by jq from the root-only file
# and passed to curl on stdin. Prints the HTTP code and loginStatus.
_cyberpanel_login_once() {
    local file="$1" dir="$2" base jar body token code status
    base="https://127.0.0.1:$DSSA_CYBERPANEL_PORT"
    jar="$(umask 077 && mktemp -- "$dir/.cyberpanel-jar.XXXXXX")" || return 1
    body="$(umask 077 && mktemp -- "$dir/.cyberpanel-login.XXXXXX")" || { rm -f -- "$jar"; return 1; }
    _cyberpanel_curl -c "$jar" -o /dev/null "$base/" >/dev/null || true
    token="$(awk '$6 == "csrftoken" {print $7}' "$jar" 2>/dev/null | tail -n 1)"
    code=000 status=none
    if [[ "$token" =~ ^[A-Za-z0-9]{32,128}$ ]]; then
        code="$(jq -cn --rawfile p "$file" --arg u "$DSSA_CYBERPANEL_USER" \
                    '{username: $u, password: ($p | rtrimstr("\n") | rtrimstr("\r")), languageSelection: "english"}' |
                _cyberpanel_curl -b "$jar" -c "$jar" -o "$body" -w '%{http_code}' \
                    -H 'Content-Type: application/json' -H "X-CSRFToken: $token" -H "Referer: $base/" \
                    --data-binary @- "$base/verifyLogin")" || true
        [[ "$code" =~ ^[0-9]{3}$ ]] || code=000
        status="$(jq -r 'if type == "object" and (.loginStatus | type) == "number" then (.loginStatus | tostring) else "none" end' \
                     "$body" 2>/dev/null)" || status=none
    fi
    rm -f -- "$jar" "$body"
    token=""
    printf '%s %s\n' "$code" "${status:-none}"
}

# curl to loopback only: no config file, no proxy, HTTPS only, no redirects.
_cyberpanel_curl() {
    env -u http_proxy -u https_proxy -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY -u all_proxy \
        -u NO_PROXY -u no_proxy -u CURL_HOME \
        curl -q -sk --noproxy '*' --proto '=https' --max-redirs 0 --max-time 10 "$@" 2>/dev/null
}

# Wait, within the deadline, for the panel to accept the sign-in.
_cyberpanel_login() {
    local file="$1" dir="$2" code status start=$SECONDS
    while :; do
        read -r code status <<< "$(_cyberpanel_login_once "$file" "$dir")"
        [[ "$code" == 200 && "$status" == 1 ]] && return 0
        (( SECONDS - start >= DSSA_CYBERPANEL_LOGIN_DEADLINE )) && {
            echo "cyberpanel: the sign-in as $DSSA_CYBERPANEL_USER did not succeed within ${DSSA_CYBERPANEL_LOGIN_DEADLINE}s (last HTTP $code, loginStatus $status)" >&2
            return 1
        }
        sleep "$DSSA_CYBERPANEL_LOGIN_INTERVAL"
    done
}

# The non-secret record. $1: administrator exists, $2: sign-in succeeded.
_cyberpanel_access_record() {
    jq -cn --argjson admin "$1" --argjson login "$2" --arg u "$DSSA_CYBERPANEL_USER" \
        --argjson port "$DSSA_CYBERPANEL_PORT" '
        {verified: {administrator: $admin, login: $login, password: $login},
         password_file: "/root/.dssa/cyberpanel-password"}
        + if $admin and $login
          then {published: true, access: {scheme: "https", port: $port, path: "/", username: $u}}
          else {published: false,
                withheld: [if $admin | not then "administrator" else empty end,
                           if $login | not then "login" else empty end]}
          end'
}

_cyberpanel_write_record() {
    local dir="$1" record="$2" tmp
    [[ -n "$record" ]] || return 1
    tmp="$(umask 077 && mktemp -- "$dir/.cyberpanel-access.XXXXXX")" || return 1
    printf '%s\n' "$record" > "$tmp" && mv -f -T -- "$tmp" "$dir/cyberpanel-access.json" || { rm -f -- "$tmp"; return 1; }
}

cyberpanel_configure_access() {
    local -
    set +x
    local dir file password admin
    dir="$(_cyberpanel_dir)"
    file="$dir/cyberpanel-password"
    _aapanel_safe_dir "$dir" || { echo "cyberpanel: /root/.dssa is not a private folder of this user; refusing" >&2; return 1; }
    if [[ -e "$dir/cyberpanel-access.json" || -L "$dir/cyberpanel-access.json" ]]; then
        [[ -d "$dir/cyberpanel-access.json" && ! -L "$dir/cyberpanel-access.json" ]] &&
            { echo "cyberpanel: the access record path is a folder; refusing" >&2; return 1; }
        rm -f -- "$dir/cyberpanel-access.json"
    fi

    admin="$(_cyberpanel_admin_exists)" ||
        { echo "cyberpanel: CyberPanel's database could not be read with its own tools; access details withheld" >&2
          _cyberpanel_write_record "$dir" "$(_cyberpanel_access_record false false)" || true
          return 1; }
    if [[ "$admin" != yes ]]; then
        # A password reset cannot create the missing account: withhold.
        echo "cyberpanel: the panel has no administrator account '$DSSA_CYBERPANEL_USER' (the vendor installer did not finish its setup); no password was set and access details are withheld. Reinstall on a fresh server or restore the snapshot." >&2
        _cyberpanel_write_record "$dir" "$(_cyberpanel_access_record false false)" || true
        return 1
    fi

    if [[ -e "$file" || -L "$file" ]]; then
        _aapanel_safe_secret "$file" ||
            { echo "cyberpanel: the stored password file is unsafe or malformed; refusing (repair it on the server)" >&2; return 1; }
        echo "cyberpanel: reusing the stored password in /root/.dssa/cyberpanel-password" >&2
    else
        password="$(LC_ALL=C tr -dc 'A-Za-z0-9' < /dev/urandom | head -c 24)"
        (( ${#password} == 24 )) || { password=""; echo "cyberpanel: could not generate a password" >&2; return 1; }
        (umask 077 && set -C && printf '%s\n' "$password" > "$file") ||
            { password=""; echo "cyberpanel: cannot store the password" >&2; return 1; }
        password=""
        _aapanel_safe_secret "$file" || { echo "cyberpanel: the new password file failed its check; refusing" >&2; return 1; }
        echo "cyberpanel: generated a password, stored root-only in /root/.dssa/cyberpanel-password" >&2
    fi
    _cyberpanel_set_password "$file" ||
        { echo "cyberpanel: setting the administrator password with the panel's adminPass tool failed; access details withheld" >&2
          _cyberpanel_write_record "$dir" "$(_cyberpanel_access_record true false)" || true
          return 1; }
    echo "cyberpanel: the administrator password was set with the panel's own tool" >&2

    if ! _cyberpanel_login "$file" "$dir"; then
        _cyberpanel_write_record "$dir" "$(_cyberpanel_access_record true false)" || true
        echo "cyberpanel: access details withheld until the sign-in succeeds" >&2
        return 1
    fi
    _cyberpanel_write_record "$dir" "$(_cyberpanel_access_record true true)" ||
        { echo "cyberpanel: cannot write the access record" >&2; return 1; }
    echo "cyberpanel: signed in as $DSSA_CYBERPANEL_USER on loopback; the login is published (the password is not)" >&2
}

# The access details to copy into the run summary: the published, verified
# HTTPS login (scheme, port, path, username), or nothing. Never the password.
cyberpanel_published_access() {
    local rec="$(_cyberpanel_dir)/cyberpanel-access.json" size
    [[ -f "$rec" && ! -L "$rec" ]] || return 0
    size="$(stat -c %s -- "$rec" 2>/dev/null)" && (( size <= 4096 )) || return 0
    jq -ces --arg u "$DSSA_CYBERPANEL_USER" --argjson port "$DSSA_CYBERPANEL_PORT" '
        select(length == 1) | .[0]
        | select(type == "object" and .published == true
               and .verified.administrator == true and .verified.login == true)
        | .access
        | select(type == "object" and .scheme == "https" and .path == "/" and .username == $u and .port == $port)
        | {scheme, port, path, username}' "$rec" 2>/dev/null || true
}

# cyberpanel_seal_password PUBLIC_KEY_PEM OUT: as aapanel_seal_password.
cyberpanel_seal_password() {
    _dssa_seal_password_file "$1" "$2" "$(_cyberpanel_dir)/cyberpanel-password" cyberpanel
}
