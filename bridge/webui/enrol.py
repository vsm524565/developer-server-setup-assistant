"""Adding a server from the web UI (Milestone 4.46).

The operator enters the server's host, port, SSH user and that user's
password once:

1. ``scan``: the master reads the host keys the server offers
   (ssh-keyscan) and shows their fingerprints. Nothing is trusted yet.
2. The operator compares a fingerprint with the server's own (for example
   from the hosting panel or the console) and confirms it.
3. ``enrol``: the confirmed key goes into the master's known_hosts; the
   password is used once, through SSH_ASKPASS, to add the master's public
   key to the user's ``~/.ssh/authorized_keys``; key login is checked;
   the server is added to the web UI's inventory. The password is then
   dropped: it is never written to disk, logged or kept.

From then on the master logs in with its own key only, exactly like the
command line, and sudo still asks on the server's terminal at apply time.

Without "Save server" (requirements item 2, decided 2026-11-25), the same
password step installs a new key made for this setup only instead
(``temporary_access``). Its authorized_keys line carries ``expiry-time``
(computed on the server, in its own time zone) and ``from=`` the
master's address as the server sees it, so OpenSSH refuses it after the
window even if removal fails. Nothing goes into the inventory or the
master's known_hosts: the entry, the trusted host key and the private key
live in one private folder, removed with the line (``end_temporary_access``).
"""

import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import tempfile
import time
from pathlib import Path

HOST_RE = re.compile(r"^[A-Za-z0-9.-]{1,253}$")
USER_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
TARGET_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
PUBKEY_RE = re.compile(r"^ssh-ed25519 [A-Za-z0-9+/=]+( [A-Za-z0-9@._-]+)?$")
FINGERPRINT_RE = re.compile(r"^SHA256:[A-Za-z0-9+/]{43}$")
KEYSCAN_TYPES = "ed25519,ecdsa,rsa"
TAG_RE = re.compile(r"^dssa-temp-[0-9a-f]{16}$")


class EnrolError(Exception):
    pass


class RemovalUnknown(EnrolError):
    """The server was asked to remove a temporary key, but its answer never
    arrived: a timeout, a dropped connection, a refused login (after a
    removal the key itself no longer logs in). The key may or may not be
    gone, so the caller keeps the cleanup pending (Codex review, round 10)."""


def _check(host, port, user=None):
    if not HOST_RE.fullmatch(host or ""):
        raise EnrolError("Invalid host.")
    if not (isinstance(port, int) and 1 <= port <= 65535):
        raise EnrolError("Invalid port.")
    if user is not None and not USER_RE.fullmatch(user):
        raise EnrolError("Invalid SSH user.")


def _host_spec(host, port):
    return host if port == 22 else f"[{host}]:{port}"


def scan(host, port, runner=subprocess.run):
    """The host keys the server offers: [{"line", "type", "fingerprint"}]."""

    _check(host, port)
    result = runner(["ssh-keyscan", "-T", "10", "-p", str(port), "-t", KEYSCAN_TYPES, host],
                    capture_output=True, text=True, timeout=30, check=False, stdin=subprocess.DEVNULL)
    keys = []
    for line in result.stdout.splitlines():
        if not line or line.startswith("#"):
            continue
        fields = line.split()
        if len(fields) < 3:
            continue
        printed = runner(["ssh-keygen", "-l", "-f", "-"], input=f"{fields[1]} {fields[2]}\n",
                         capture_output=True, text=True, timeout=10, check=False)
        parts = printed.stdout.split()
        if printed.returncode == 0 and len(parts) >= 2 and FINGERPRINT_RE.fullmatch(parts[1]):
            keys.append({"line": f"{_host_spec(host, port)} {fields[1]} {fields[2]}",
                         "type": fields[1], "fingerprint": parts[1]})
    if not keys:
        raise EnrolError(f"No host key could be read from {host}:{port}.")
    return keys


def _add_known_host(known_hosts, line):
    known = Path(known_hosts)
    known.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    existing = known.read_text().splitlines() if known.exists() else []
    if line not in existing:
        with open(known, "a") as handle:
            handle.write(line + "\n")
        os.chmod(known, 0o600)


# DSSA's writes to one server's authorized_keys (enrolment appends and the
# temporary-key removal) hold this lock, so a removal never replaces a newer
# file with its stale staged copy (Codex review, 2026-11-27). Other writers
# (the user, other tools) do not take it.
LOCK_FILE = '"$HOME/.ssh/.dssa-authorized_keys.lock"'
# Time budgets (Codex review, 2026-11-27). A removal that finds the lock busy
# still has to run its read-only check and print a marker before the outer
# subprocess timeout, or a busy lock would look like a lost reply. So:
#   SSH_CONNECT_TIMEOUT + LOCK_WAIT + CHECK_MARGIN <= REMOVE_TIMEOUT
# and the password session (appends) has the same headroom at 60 s.
SSH_CONNECT_TIMEOUT = 10
LOCK_WAIT = 20
CHECK_MARGIN = 15
REMOVE_TIMEOUT = 60
PASSWORD_SESSION_TIMEOUT = 60


def _append_command(line, unless_present=None):
    """POSIX sh: append one line to ~/.ssh/authorized_keys under DSSA's lock.

    line is a shell word (quoted by the caller). If the file does not end in
    a newline, one is added first, so the new line never merges with the
    user's last line; if that last byte cannot be read, nothing is written
    and the command fails (exit 3). unless_present: skip when this exact
    line is already there."""

    f = '"$f"'
    skip = f"grep -qxF {unless_present} {f} && exit 0" if unless_present else ":"
    return "\n".join([
        "umask 077",
        "mkdir -p ~/.ssh || exit 3",
        "(",
        f"  flock -w {LOCK_WAIT} 9 || {{ echo 'could not lock authorized_keys' >&2; exit 3; }}",
        "  f=~/.ssh/authorized_keys",
        f"  touch {f} || exit 3",
        f"  {skip}",
        f"  if [ -s {f} ]; then",
        # The x keeps $(...) from dropping a final newline; tail failing aborts.
        f"    last=$(tail -c 1 {f} && echo x) || {{ echo 'could not read the end of authorized_keys' >&2; exit 3; }}",
        f"    [ \"$last\" = \"$(printf '\\nx')\" ] || printf '\\n' >> {f} || exit 3",
        "  fi",
        f"  printf '%s\\n' {line} >> {f} || exit 3",
        f") 9>>{LOCK_FILE}",
    ])


def _askpass_script(directory):
    script = Path(directory) / "askpass"
    script.write_text('#!/bin/sh\nprintf "%s\\n" "$DSSA_ASKPASS_SECRET"\n')
    script.chmod(stat.S_IRWXU)
    return script


def enrol(target_id, host, port, user, password, fingerprint, keys, master_key, known_hosts,
          inventory, lab=False, runner=subprocess.run):
    """Trust the confirmed host key, install the master key, check key login,
    and add the server to the inventory. Returns the inventory entry."""

    _check(host, port, user)
    if not TARGET_RE.fullmatch(target_id or ""):
        raise EnrolError("Invalid server name (lower case letters, digits, _ and -).")
    chosen = [k for k in keys if k["fingerprint"] == fingerprint]
    if len(chosen) != 1:
        raise EnrolError("Confirm exactly one of the fingerprints the server offered.")
    master_key = Path(master_key)
    public = Path(f"{master_key}.pub").read_text().strip()
    if not PUBKEY_RE.fullmatch(public):
        raise EnrolError("The master's public key is not a plain ed25519 key.")
    entries = _load_inventory(inventory)
    if any(s["target_id"] == target_id for s in entries["servers"]):
        raise EnrolError(f"A server named {target_id} already exists.")

    _add_known_host(known_hosts, chosen[0]["line"])
    common = ["-F", "/dev/null", "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={known_hosts}",
              "-o", "GlobalKnownHostsFile=/dev/null", "-o", f"ConnectTimeout={SSH_CONNECT_TIMEOUT}",
              "-p", str(port), "-l", user]
    install = _append_command(f"'{public}'", unless_present=f"'{public}'")
    with tempfile.TemporaryDirectory(prefix="dssa-enrol-") as private:
        os.chmod(private, 0o700)
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": os.environ.get("HOME", private),
               "SSH_ASKPASS": str(_askpass_script(private)), "SSH_ASKPASS_REQUIRE": "force",
               "DISPLAY": "dssa:0", "DSSA_ASKPASS_SECRET": password}
        result = runner(["ssh", *common, "-o", "PubkeyAuthentication=no",
                         "-o", "PreferredAuthentications=password,keyboard-interactive",
                         "-o", "NumberOfPasswordPrompts=1", "--", host, install],
                        env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                        timeout=PASSWORD_SESSION_TIMEOUT, check=False)
        del env["DSSA_ASKPASS_SECRET"]
    password = None  # noqa: F841  (dropped; never stored)
    if result.returncode != 0:
        raise EnrolError("Logging in with the password failed: "
                         + (result.stderr.strip().splitlines() or ["no detail"])[-1])

    check = runner(["ssh", *common, "-i", str(master_key), "-o", "BatchMode=yes",
                    "-o", "IdentitiesOnly=yes", "--", host, "true"],
                   stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30, check=False)
    if check.returncode != 0:
        raise EnrolError("The master's key was installed, but key login does not work yet.")

    entry = {"target_id": target_id, "host": host, "ssh_user": user, "ssh_port": port,
             "ssh_key": str(master_key), "platform": "linux", "enabled": True, "lab": bool(lab)}
    entries["servers"].append(entry)
    _save_inventory(inventory, entries)
    return entry


def remove_saved(target_id, inventory, known_hosts, runner=subprocess.run):
    """Forget a saved server: its inventory entry and, unless another saved
    server uses the same address, the host keys pinned for it. Returns the
    removed entry. DSSA's key on the server itself is not touched."""

    entries = _load_inventory(inventory)
    found = [s for s in entries["servers"] if s.get("target_id") == target_id]
    if not found:
        raise EnrolError(f"There is no saved server named {target_id}.")
    entry = found[0]
    entries["servers"] = [s for s in entries["servers"] if s.get("target_id") != target_id]
    _save_inventory(inventory, entries)
    host, port = entry.get("host"), entry.get("ssh_port") or 22
    known = Path(known_hosts)
    if host and known.is_file() and not any(s.get("host") == host for s in entries["servers"]):
        for name in (host, f"[{host}]:{port}") if int(port) != 22 else (host,):
            runner(["ssh-keygen", "-R", name, "-f", str(known)], stdin=subprocess.DEVNULL,
                   capture_output=True, text=True, timeout=15, check=False)
        Path(f"{known}.old").unlink(missing_ok=True)  # ssh-keygen's copy of the earlier file
    return entry


def _load_inventory(path):
    path = Path(path)
    if not path.exists():
        return {"schema_version": "1.0", "servers": []}
    return json.loads(path.read_text())


def _save_inventory(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as handle:
        json.dump(data, handle, indent=2)
    os.replace(tmp, path)


# --- temporary access (requirements item 2) -----------------------------------------

def _ssh_common(known_hosts, port, user):
    return ["-F", "/dev/null", "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={known_hosts}",
            "-o", "GlobalKnownHostsFile=/dev/null", "-o", f"ConnectTimeout={SSH_CONNECT_TIMEOUT}",
            "-p", str(port), "-l", user]


def _with_password(runner, common, host, command, password):
    with tempfile.TemporaryDirectory(prefix="dssa-enrol-") as private:
        os.chmod(private, 0o700)
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": os.environ.get("HOME", private),
               "SSH_ASKPASS": str(_askpass_script(private)), "SSH_ASKPASS_REQUIRE": "force",
               "DISPLAY": "dssa:0", "DSSA_ASKPASS_SECRET": password}
        result = runner(["ssh", *common, "-o", "PubkeyAuthentication=no",
                         "-o", "PreferredAuthentications=password,keyboard-interactive",
                         "-o", "NumberOfPasswordPrompts=1", "--", host, command],
                        env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                        timeout=PASSWORD_SESSION_TIMEOUT, check=False)
        del env["DSSA_ASKPASS_SECRET"]
    return result


def _with_key(runner, entry, directory, command, timeout=30):
    common = _ssh_common(Path(directory) / "known_hosts", entry["ssh_port"], entry["ssh_user"])
    return runner(["ssh", *common, "-i", entry["ssh_key"], "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
                   "--", entry["host"], command],
                  stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout, check=False)


def temporary_access(target_id, host, port, user, password, fingerprint, keys, directory, owner,
                     lab=False, window=3600, runner=subprocess.run, now=time.time):
    """Install a key made for this setup only. Returns the meta record
    (also written to ``directory/meta.json``). ``directory`` must not exist."""

    _check(host, port, user)
    if not TARGET_RE.fullmatch(target_id or ""):
        raise EnrolError("Invalid server name (lower case letters, digits, _ and -).")
    chosen = [k for k in keys if k["fingerprint"] == fingerprint]
    if len(chosen) != 1:
        raise EnrolError("Confirm exactly one of the fingerprints the server offered.")
    directory = Path(directory)
    directory.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    directory.mkdir(mode=0o700)
    try:
        tag = f"dssa-temp-{secrets.token_hex(8)}"
        key = directory / "key"
        made = runner(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", tag, "-f", str(key)],
                      stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30, check=False)
        public = Path(f"{key}.pub").read_text().strip() if made.returncode == 0 else ""
        if not PUBKEY_RE.fullmatch(public) or not public.endswith(" " + tag):
            raise EnrolError("Could not make the temporary key.")
        known = directory / "known_hosts"
        _add_known_host(known, chosen[0]["line"])
        expires = int(now()) + int(window)
        # The server formats the expiry in its own time zone and reads the
        # master's address from SSH_CLIENT; refuse if either is missing.
        install = (
            'ip=${SSH_CLIENT%% *}; '
            'case "$ip" in ""|*[!0-9a-fA-F.:]*) echo "no client address" >&2; exit 3;; esac; '
            f'when=$(date -d @{expires} +%Y%m%d%H%M) || exit 3; '
            + _append_command('"expiry-time=\\"$when\\",from=\\"$ip\\",no-port-forwarding,'
                              f'no-agent-forwarding,no-X11-forwarding {public}"')
        )
        result = _with_password(runner, _ssh_common(known, port, user), host, install, password)
        if result.returncode != 0:
            raise EnrolError("Logging in with the password failed: "
                             + (result.stderr.strip().splitlines() or ["no detail"])[-1])
        entry = {"target_id": target_id, "host": host, "ssh_user": user, "ssh_port": port,
                 "ssh_key": str(key), "platform": "linux", "enabled": True, "lab": bool(lab)}
        meta = {"target_id": target_id, "owner": owner, "tag": tag, "created": int(now()),
                "expires": expires, "host": host, "entry": entry}
        _save_inventory(directory / "inventory.json", {"schema_version": "1.0", "servers": [entry]})
        if _with_key(runner, entry, directory, "true").returncode != 0:
            # The new key can't log in, so it can't remove itself: use the
            # password session once more, then drop the password.
            _with_password(runner, _ssh_common(known, port, user), host, _remove_command(tag), password)
            raise EnrolError("The temporary key was installed, but key login does not work; it was removed again.")
        _save_inventory(directory / "meta.json", meta)
        return meta
    except BaseException:
        if directory.exists() and not (directory / "meta.json").exists():
            shutil.rmtree(directory, ignore_errors=True)
        raise
    finally:
        password = None  # noqa: F841  (dropped; never stored)


REMOVED_MARK = "DSSA-KEY-REMOVED"
PRESENT_MARK = "DSSA-KEY-PRESENT"
UNKNOWN_MARK = "DSSA-KEY-UNKNOWN"


def _remove_command(tag):
    """POSIX sh (plus mktemp, stat and flock). The last line names the
    outcome (round 10); REMOVED only follows a check that the line is absent
    (round 11).

    Round 12: authorized_keys is never written in place. Only a regular file
    owned by this user is rewritten, and only this way:

    1. mktemp makes a private file next to it, in ~/.ssh (same file system);
    2. grep -v writes the other lines into it (it is 0600 while written);
    3. the staged copy must be complete: grep read everything (exit 0 or 1),
       it has exactly as many lines as the original has other lines, and the
       tagged line is not in it; then it gets the original's mode (stat -c
       %a, so a read-only 0400 file stays 0400);
    4. mv replaces authorized_keys with it in one rename (restorecon restores
       the SELinux label where there is one).

    2026-11-27: steps 1-4 run only while DSSA's lock is held (the same lock
    as every enrolment append), so a concurrent append or removal can never
    be undone by this rename. Without the lock (flock missing, the lock file
    cannot be made, or it stays busy), nothing is written and the check alone
    reports PRESENT, REMOVED or UNKNOWN.

    Any failure leaves authorized_keys untouched and removes the staged file;
    the check that follows then reports PRESENT or UNKNOWN."""

    f, s = '"$f"', '"$s"'
    rewrite = [
        f'  if [ -f {f} ] && [ ! -L {f} ] && [ -O {f} ] && grep -q -F "$t" {f} 2>/dev/null; then',
        f'    s=$(mktemp "$f.dssa.XXXXXX" 2>/dev/null) || s=""',
        f'    m=$(stat -c %a {f} 2>/dev/null) || m=""',
        f'    if [ -n {s} ] && [ -n "$m" ]; then',
        f'      grep -v -F "$t" {f} > {s}; r=$?',
        f'      want=$(grep -c -v -F "$t" {f}); have=$(wc -l < {s})',
        f'      if [ "$r" -le 1 ] && [ "$want" -eq "$have" ] 2>/dev/null && ! grep -q -F "$t" {s} \\',
        f'         && chmod "$m" {s}; then',
        f'        mv -f {s} {f} && s="" && {{ command -v restorecon >/dev/null 2>&1 && restorecon {f} 2>/dev/null; true; }}',
        "      fi",
        "    fi",
        f'    [ -n {s} ] && rm -f {s}',
        "  fi",
    ]
    check = [
        f'  grep -q -F "$t" {f} 2>/dev/null; r=$?',
        f'  if [ "$r" -eq 0 ]; then echo "{PRESENT_MARK} {tag}"; exit 1; fi',
        f'  if [ "$r" -eq 1 ]; then echo "{REMOVED_MARK} {tag}"; exit 0; fi',
        f'  if [ ! -e {f} ] && [ ! -L {f} ]; then',
        f'    if [ -d ~/.ssh ] && [ -r ~/.ssh ] && [ -x ~/.ssh ]; then echo "{REMOVED_MARK} {tag}"; exit 0; fi',
        f'    if [ ! -e ~/.ssh ] && [ ! -L ~/.ssh ] && [ -x ~ ]; then echo "{REMOVED_MARK} {tag}"; exit 0; fi',
        "  fi",
        f'  echo "{UNKNOWN_MARK} {tag}"; exit 2',
    ]
    return "\n".join([
        f'umask 077; f=~/.ssh/authorized_keys; t=" {tag}"; s=""; l={LOCK_FILE}',
        # true (not the special built-in :) so a failed redirection does not end sh.
        'if [ -d ~/.ssh ] && true >> "$l" 2>/dev/null; then',
        "(",
        f"  if flock -w {LOCK_WAIT} 9 2>/dev/null; then",
        *["  " + line for line in rewrite],
        "  fi",
        *check,
        ') 9>>"$l"',
        "else",
        "(",
        *check,
        ")",
        "fi",
    ])


def end_temporary_access(directory, runner=subprocess.run):
    """Remove exactly the line DSSA added, then the private folder.

    Returns True when the server confirmed the line is gone, False when it
    confirmed the line is still there (the folder is kept for a retry; the
    line stops working at its expiry-time anyway). Raises RemovalUnknown
    when no confirmation arrived; the folder is kept."""

    directory = Path(directory)
    meta = json.loads((directory / "meta.json").read_text())
    tag = meta["tag"]
    if not TAG_RE.fullmatch(tag):
        raise EnrolError("Invalid temporary access record.")
    try:
        result = _with_key(runner, meta["entry"], directory, _remove_command(tag), timeout=REMOVE_TIMEOUT)
    except (OSError, subprocess.SubprocessError) as error:
        raise RemovalUnknown(f"no answer from the server: {error}") from error
    lines = (result.stdout or "").splitlines()
    if f"{REMOVED_MARK} {tag}" in lines:
        shutil.rmtree(directory, ignore_errors=True)
        return True
    if f"{PRESENT_MARK} {tag}" in lines:
        return False
    if f"{UNKNOWN_MARK} {tag}" in lines:
        raise RemovalUnknown("the server could not check whether the key line is gone "
                             "(authorized_keys or ~/.ssh is unreadable)")
    detail = ((result.stderr or "").strip().splitlines() or [f"exit {result.returncode}"])[-1]
    raise RemovalUnknown(f"the server did not confirm the removal ({detail})")


def discard_temporary_access(directory):
    """Delete the private folder without logging in (after the line expired)."""

    shutil.rmtree(Path(directory), ignore_errors=True)
