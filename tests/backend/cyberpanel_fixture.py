"""A stand-in CyberPanel for the access hook's tests (no real panel).

The panel's Python answers DSSA's fixed scripts (administrator state, the
password set from a file) and adminPass.py --password-file; the loopback
curl serves the sign-in page's CSRF cookie and /verifyLogin like Django:
the cookie, the X-CSRFToken header and the Referer are required, and the
password must equal the one last set. Every call's command line is kept in
MOCK_STATE/cyberpanel/ so tests can prove no password was on it.

Switches (files in MOCK_STATE/cyberpanel/): admins, admin (counts/flags),
db_broken, setpass_fails, login_fails, no_csrf.
"""

import os
import textwrap
from pathlib import Path

TOKEN = "a" * 32

PYTHON = textwrap.dedent('''\
    #!/bin/bash
    S="$MOCK_STATE/cyberpanel"
    mkdir -p "$S"
    printf '%s\\n' "$*" >> "$S/python_argv.txt"
    [[ "$PWD" == */usr/local/CyberCP ]] || { echo "wrong folder: $PWD" >&2; exit 8; }
    if [[ "$1" == "-" ]]; then
        script="$(cat)"
        if grep -q "Administrator.objects.count" <<< "$script"; then
            [[ -f "$S/db_broken" ]] && exit 1
            printf 'admins=%s admin=%s\\n' "$(cat "$S/admins" 2>/dev/null || echo 1)" "$(cat "$S/admin" 2>/dev/null || echo 1)"
            exit 0
        fi
        if grep -q "hash_password" <<< "$script"; then
            [[ -f "$S/setpass_fails" ]] && exit 1
            head -n 1 "$2" | tr -d '\\r\\n' > "$S/admin_password"
            echo set
            exit 0
        fi
        exit 9
    fi
    if [[ "$1" == */plogical/adminPass.py && "$2" == "--password-file" && $# == 3 ]]; then
        [[ -f "$S/setpass_fails" ]] && exit 1
        head -n 1 "$3" | tr -d '\\r\\n' > "$S/admin_password"
        echo "Admin password successfully changed!"
        exit 0
    fi
    exit 9
    ''')

CURL = textwrap.dedent('''\
    #!/usr/bin/env python3
    import json, os, sys
    args = sys.argv[1:]
    S = os.path.join(os.environ["MOCK_STATE"], "cyberpanel")
    url = next((a for a in args if a.startswith("https://127.0.0.1:8090")), None)
    if url is None:
        os.execv(REAL, [REAL] + args)
    os.makedirs(S, exist_ok=True)
    with open(os.path.join(S, "curl_argv.txt"), "a") as log:
        log.write(" ".join(args) + "\\n")
    def opt(name):
        return args[args.index(name) + 1] if name in args else None
    headers = [args[i + 1] for i, a in enumerate(args) if a == "-H"]
    out, jar_in, jar_out = opt("-o"), opt("-b"), opt("-c")
    def write(body):
        if out and out != "/dev/null":
            open(out, "w").write(body)
    if url.endswith(":8090/"):
        if jar_out and not os.path.exists(os.path.join(S, "no_csrf")):
            open(jar_out, "w").write("# Netscape HTTP Cookie File\\n127.0.0.1\\tFALSE\\t/\\tTRUE\\t0\\tcsrftoken\\t" + TOKEN + "\\n")
        write("<html>CyberPanel</html>")
        sys.exit(0)
    if url.endswith("/verifyLogin"):
        data = json.loads(sys.stdin.read() or "null")
        jar = open(jar_in).read() if jar_in and os.path.exists(jar_in) else ""
        ok_csrf = ("csrftoken\\t" + TOKEN) in jar and ("X-CSRFToken: " + TOKEN) in headers \\
            and "Referer: https://127.0.0.1:8090/" in headers and "--data-binary" in args and "@-" in args
        if not ok_csrf:
            write("<h1>Forbidden (403)</h1>")
            print("403", end="")
            sys.exit(0)
        stored = os.path.join(S, "admin_password")
        good = (os.path.exists(stored) and not os.path.exists(os.path.join(S, "login_fails"))
                and data.get("username") == "admin" and data.get("password") == open(stored).read())
        write(json.dumps({"userID": 1 if good else 0, "loginStatus": 1 if good else 0,
                          "error_message": "None" if good else "wrong password"}))
        print("200", end="")
        sys.exit(0)
    sys.exit(7)
    ''')


def install_fake_cyberpanel(root, state, tools, password_file_flag=True):
    """Make the panel folder's Python and adminPass.py, and put the loopback
    curl first on PATH (state/bin), delegating everything else to tools/curl."""

    home = Path(root) / "usr/local/CyberCP"
    (home / "bin").mkdir(parents=True, exist_ok=True)
    (home / "plogical").mkdir(parents=True, exist_ok=True)
    python = home / "bin/python"
    python.write_text(PYTHON)
    python.chmod(0o755)
    (home / "plogical/adminPass.py").write_text(
        "parser.add_argument('--password', help='New Password')\n"
        + ("parser.add_argument('--password-file', help='...')\n" if password_file_flag else ""))
    bin_dir = Path(state) / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    curl = bin_dir / "curl"
    curl.write_text(CURL.replace("REAL", repr(str(Path(tools) / "curl"))).replace("TOKEN", repr(TOKEN)))
    curl.chmod(0o755)
    return Path(state) / "cyberpanel"


def switch(state, name, value="1"):
    folder = Path(state) / "cyberpanel"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(value)


def unswitch(state, name):
    (Path(state) / "cyberpanel" / name).unlink(missing_ok=True)


def recorded(state, name):
    path = Path(state) / "cyberpanel" / name
    return path.read_text() if path.exists() else ""


__all__ = ["install_fake_cyberpanel", "switch", "unswitch", "recorded", "TOKEN", "os"]
