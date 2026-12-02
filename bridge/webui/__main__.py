"""python -m bridge.webui init | adduser NAME | deluser NAME | users | serve ...

  init      create the private state folder and the master's SSH key
            (~/.ssh/dssa_master_ed25519, ed25519, no passphrase: it is the
            key the master logs in to servers with; keep the master secure)
  adduser   add a web UI user, or reset one's password (asked twice on this
            terminal); the user must choose a new password at first sign-in
  deluser   remove a web UI user; their open sessions end
  users     list the web UI users
  serve     --host 0.0.0.0 --port 8443 --cert FULLCHAIN.pem --key KEY.pem
            (plain HTTP only with --host 127.0.0.1, behind a reverse proxy).
            Release mode by default: no lab servers, no draft components.
            --testing: lab servers and the lab-only draft gate (lab use only)
            --api-socket PATH [--api-group GROUP]: JSON API for the Node.js
            frontend on a 0660 Unix socket (same process, same sessions)
  version   print the DSSA version
  plan-owners [--dry-run]
            record who owns plans made on temporary servers before ownership
            records existed (serve also does this when it starts); --dry-run
            only prints what would be recorded

State folder: $DSSA_WEBUI_HOME, else ~/.config/dssa-webui (mode 0700).
"""

import argparse
import getpass
import os
import subprocess
import sys
from pathlib import Path

from bridge.webui.app import App, Config, serve
from bridge.webui.auth import AuthError, Users
from bridge.webui.version import VERSION


def config(args):
    home = Path(os.environ.get("DSSA_WEBUI_HOME") or Path.home() / ".config/dssa-webui")
    return Config(home, definitions_dir=os.environ.get("DSSA_DEFINITIONS_DIR") or None,
                  master_key=getattr(args, "master_key", None), testing=getattr(args, "testing", False))


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m bridge.webui")
    sub = parser.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init")
    init.add_argument("--master-key")
    for name in ("adduser", "deluser"):
        sub.add_parser(name).add_argument("name")
    sub.add_parser("users")
    srv = sub.add_parser("serve")
    srv.add_argument("--host", default="127.0.0.1")
    srv.add_argument("--port", type=int, default=8443)
    srv.add_argument("--cert")
    srv.add_argument("--key")
    srv.add_argument("--master-key")
    srv.add_argument("--testing", action="store_true")
    srv.add_argument("--api-socket")
    srv.add_argument("--api-group")
    srv.add_argument("--api-only", action="store_true", help="Unix API only; no Python HTTP pages")
    sub.add_parser("version")
    owners = sub.add_parser("plan-owners")
    owners.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "serve" and args.api_only and not args.api_socket:
        parser.error("--api-only requires --api-socket")
    if args.command == "version":
        print(VERSION)
        return 0
    cfg = config(args)

    if args.command == "init":
        cfg.home.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(cfg.home, 0o700)
        if not cfg.master_key.exists():
            cfg.master_key.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "dssa-master",
                            "-f", str(cfg.master_key)], check=True, stdin=subprocess.DEVNULL)
        fingerprint = subprocess.run(["ssh-keygen", "-l", "-f", f"{cfg.master_key}.pub"],
                                     capture_output=True, text=True, check=True).stdout.strip()
        print(f"State folder: {cfg.home}\nMaster key  : {cfg.master_key}\n              {fingerprint}")
        return 0
    users = Users(cfg.users)
    try:
        if args.command == "adduser":
            first = getpass.getpass(f"Password for {args.name}: ")
            if first != getpass.getpass("Again: "):
                print("The passwords differ; nothing changed.", file=sys.stderr)
                return 2
            existed = args.name in users.names()
            users.add(args.name, first, must_change=True)
            print(f"{'Reset' if existed else 'Added'} {args.name}; they choose a new password at first sign-in.")
            return 0
        if args.command == "deluser":
            users.remove(args.name)
            print(f"Removed {args.name}.")
            return 0
        if args.command == "users":
            print("\n".join(users.names()) or "No users yet.")
            return 0
    except AuthError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2
    if args.command == "plan-owners":
        app = App(cfg, upgrade=False)
        found = app.legacy_plan_owners() if args.dry_run else app.upgrade_legacy_plans()
        for plan_id, record in sorted(found.items()):
            print(f"{plan_id}  {record['target']:<16} {record['source']:<13} owner={record['owner'] or '-'}")
        print(f"{len(found)} plan(s) {'would be' if args.dry_run else 'were'} recorded; "
              f"{len(app.plan_owners) - (0 if args.dry_run else len(found))} already had a record.")
        return 0
    if args.command == "serve":
        if not users.names():
            print("ERROR: Add a user first: python -m bridge.webui adduser NAME", file=sys.stderr)
            return 2
        if bool(args.cert) != bool(args.key):
            print("ERROR: --cert and --key go together.", file=sys.stderr)
            return 2
        if args.api_only:
            from bridge.webui.app import serve_api_only
            serve_api_only(App(cfg), args.api_socket, args.api_group)
        else:
            serve(App(cfg), args.host, args.port, args.cert, args.key, args.api_socket, args.api_group)
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
