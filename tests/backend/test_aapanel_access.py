"""aaPanel access (docs/design/aapanel-vendor-interface.md): the aaPanel
adapter in aapanel_configure_access (bt 6, 5 and 28 over stdin, wherever the
vendor's bt tool is installed: no build or release pin since 2026-12-02),
its read-back, its loopback readiness check, secret absence, and the
owner's "Set up panel access" for an installed panel (runner_access).

The vendor's bt CLI, its user database and the panel's loopback page are
fixtures modelling the lab observations: each operation reads one stdin
line; bt 5 prints the new password; a refusal can exit 0; the page answers
only a browser User-Agent. Fixtures do not establish compatibility.
"""

import hashlib
import json
import os
import shlex
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bridge.webui import app as webui_app
from tests.backend.test_components import load
from tests.backend.test_journal_rollback import PLAN_A
from tests.backend.test_panels import PanelServer

FAKE_BT = r"""#!/bin/bash
printf '%s\n' "$0" "$@" >> "$MOCK_STATE/bt_argv.txt"
env > "$MOCK_STATE/bt_env_$1.txt"
[[ -t 0 ]] && echo stdin >> "$MOCK_STATE/bt_tty.txt"
[[ "$(ps -o sid= -p $$ | tr -d ' ')" == "$$" ]] || echo "op $1" >> "$MOCK_STATE/bt_not_session_leader.txt"
IFS= read -r line || line=""
mode="$(cat "$MOCK_STATE/bt_mode" 2>/dev/null)"
panel="$DSSA_ROOT/www/server/panel"
[[ "$mode" == fail ]] && exit 3
case "$1" in
  5) printf '%s\n' "$line" >> "$MOCK_STATE/bt_password_received"
     echo "|-New password: $line"
     echo "debug: password=$line" >&2 ;;
  6) if [[ "$mode" == refuse6 ]]; then echo "|-Error: username"; exit 0; fi
     python3 -c 'import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); c.execute("update users set username=? where id=1",(sys.argv[2],)); c.commit()' \
         "$panel/data/default.db" "$line" ;;
  28) if [[ "$mode" == refuse ]]; then echo "setting error: entrance"; exit 0; fi
      if [[ "$mode" == nul ]]; then printf '/aap\0anel' > "$panel/data/admin_path.pl"
      else printf '%s' "$line" > "$panel/data/admin_path.pl"; fi
      echo restart >> "$MOCK_STATE/bt_restarts" ;;
  8) echo called >> "$MOCK_STATE/bt_8_called" ;;
esac
exit 0
"""

# A loopback-aware curl in front of the shared mock: requests to
# 127.0.0.1 are answered from loopback.json (a list, consumed in order, the
# last entry sticky); everything else goes to the shared mock.
FAKE_CURL = r"""#!/bin/bash
url="${@: -1}"
if [[ "$url" != http*://127.0.0.1:* ]]; then exec "$MOCK_STATE/realbin/curl" "$@"; fi
printf '%s\n' "$*" >> "$MOCK_STATE/loopback_calls.txt"
env | grep -iE '^(https?|all|no)_proxy=|^CURL_HOME=' >> "$MOCK_STATE/loopback_proxy_env.txt"
out=""; prev=""
for a in "$@"; do [[ "$prev" == -o ]] && out="$a"; prev="$a"; done
python3 - "$MOCK_STATE" "$out" <<'PY'
import json, os, sys
state, out = sys.argv[1], sys.argv[2]
responses = json.load(open(os.path.join(state, "loopback.json")))
counter = os.path.join(state, "loopback_index")
i = int(open(counter).read()) if os.path.exists(counter) else 0
open(counter, "w").write(str(i + 1))
r = responses[min(i, len(responses) - 1)]
if out:
    open(out, "w").write(r.get("body", ""))
print("%03d" % r["code"], end="")
sys.exit(r.get("exit", 7 if r["code"] == 0 else 0))
PY
"""

TOOLS_PY = "# stand-in for /www/server/panel/tools.py\n"
MARKER = "<title>aaPanel Linux panel</title>"   # observed on both lab builds (8.0.8)
PAGE = f'<html><head>{MARKER}</head><body>login</body></html>'

INSTALLER = ("#!/bin/bash\n"
             'echo "password: S3cretFromVendor"\n'
             'p="$DSSA_ROOT/www/server/panel"; mkdir -p "$p/data"\n'
             f'printf %s {shlex.quote(TOOLS_PY)} > "$p/tools.py"\n'
             "printf '19025\\n' > \"$p/data/port.pl\"\n"
             "printf '/vendorEntry1' > \"$p/data/admin_path.pl\"\n"
             "printf 'True' > \"$p/data/ssl.pl\"\n"
             'python3 -c \'import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); '
             'c.execute("create table users (id integer primary key, username text, password text)"); '
             'c.execute("insert into users values (1, ?, ?)", ("vendorusr", "hash")); c.commit()\' "$p/data/default.db"\n'
             "exit 0\n")

OPS = "5,6,28"
VENDOR_ACCESS = {"scheme": "https", "port": 19025, "path": "/aapanel", "username": "aapanel"}
APPLY = Path(__file__).resolve().parents[2] / "backend/linux/engine/apply.sh"


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


class AapanelAccessTests(PanelServer):

    def setUp(self):
        super().setUp()
        # As on the servers, the bt on PATH is a link to the real wrapper
        # (/usr/bin/bt -> /etc/init.d/bt); DSSA runs the resolved file.
        self.wrapper = self.state / "init.d" / "bt"
        self.wrapper.parent.mkdir()
        self.wrapper.write_text(FAKE_BT)
        self.wrapper.chmod(0o755)
        (self.tools / "bt").symlink_to(self.wrapper)
        real = self.state / "realbin"
        real.mkdir()
        (real / "curl").symlink_to(os.readlink(self.tools / "curl"))
        (self.tools / "curl").unlink()
        (self.tools / "curl").write_text(FAKE_CURL)
        (self.tools / "curl").chmod(0o755)
        self.loopback({"code": 200, "body": PAGE})
        self.url = next(st["url"] for v in load("aapanel")["variants"] for st in v["steps"]
                        if st["type"] == "vendor_installer")
        self.write("installers.json", {self.url: INSTALLER})

    def loopback(self, *responses):
        self.write("loopback.json", list(responses))
        (self.state / "loopback_index").unlink(missing_ok=True)

    def gate(self, ops=OPS, os_id="ubuntu", version="24.04", deadline=None):
        line = f'{os_id} {version} {sha(FAKE_BT)} {sha(TOOLS_PY)} {ops}'
        fast = (f"\nDSSA_AAPANEL_READY_DEADLINE={deadline}\nDSSA_AAPANEL_READY_INTERVAL=0.1" if deadline else "")
        return (f'_aapanel_verified_builds() {{ echo "{line}"; }}{fast}\n'
                f'DSSA_AAPANEL_PAGE_MARKER={shlex.quote(MARKER)}')

    def run_install(self, ops=OPS, mode=None, deadline=None):
        if mode:
            (self.state / "bt_mode").write_text(mode)
        prelude = self.gate(ops, deadline=deadline) if ops else ""
        return self.install_definition(load("aapanel"), "apt", prelude)

    def hook(self, ops=OPS, deadline=None):
        return self.bash(f"{self.gate(ops, deadline=deadline)}\naapanel_configure_access")

    def dssa(self, name):
        return self.root / "root/.dssa" / name

    def panel(self, name=""):
        return self.root / "www/server/panel" / name

    def password(self):
        return self.dssa("aapanel-password").read_text().strip()

    def record(self):
        return json.loads(self.dssa("aapanel-access.json").read_text())

    def state_text(self, name):
        path = self.state / name
        return path.read_text() if path.exists() else ""

    def html(self, result):
        with tempfile.TemporaryDirectory() as runs:
            (Path(runs) / PLAN_A).mkdir()
            (Path(runs) / PLAN_A / "summary.json").write_text(json.dumps({"status": "done", "results": [result]}))
            plan = {"steps": [{"component": "aapanel"}]}
            with mock.patch.object(webui_app.run, "runs_dir", return_value=Path(runs)):
                return webui_app.already_run(PLAN_A) + webui_app.saved_run_report(PLAN_A, plan, "203.0.113.5")

    def surfaces(self, run, result):
        """Every DSSA output surface plus what the vendor CLI received
        through argv and its environment."""
        installed = self.root / "var/lib/dssa/installed.json"
        access = self.dssa("aapanel-access.json")
        env = "".join(p.read_text() for p in self.state.glob("bt_env_*.txt"))
        return {"run log / job output": run.stdout + run.stderr, "journal": self.journal(),
                "result / summary": json.dumps(result),
                "install record": installed.read_text() if installed.exists() else "",
                "access record": access.read_text() if access.exists() else "", "HTML": self.html(result),
                "vendor argv": self.state_text("bt_argv.txt"), "vendor environment": env,
                "loopback requests": self.state_text("loopback_calls.txt")}

    def assert_absent(self, values, run, result):
        for value in values:
            for where, text in self.surfaces(run, result).items():
                with self.subTest(value=value[:6], surface=where):
                    self.assertNotIn(value, text)

    def prepare_panel(self, username="vendorusr", port="19025\n", entrance="/vendorEntry1"):
        data = self.panel("data")
        data.mkdir(parents=True, exist_ok=True)
        self.panel("tools.py").write_text(TOOLS_PY)
        (data / "port.pl").write_text(port)
        (data / "admin_path.pl").write_text(entrance)
        (data / "ssl.pl").write_text("True")
        db = data / "default.db"
        db.unlink(missing_ok=True)
        c = sqlite3.connect(db)
        c.execute("create table users (id integer primary key, username text, password text)")
        c.execute("insert into users values (1, ?, 'hash')", (username,))
        c.commit()
        c.close()

    def reset_storage(self):
        if not self.panel("tools.py").exists():
            self.prepare_panel()
        folder = self.root / "root/.dssa"
        if folder.exists():
            for child in folder.iterdir():
                child.unlink()
        else:
            folder.mkdir(mode=0o700)
        folder.chmod(0o700)
        for name in ("bt_argv.txt", "bt_mode", "loopback_calls.txt"):
            (self.state / name).unlink(missing_ok=True)

    # --- installer output -------------------------------------------------------

    def test_unlabeled_installer_secrets_never_reach_dssa_output(self):
        """aaPanel's installer output is discarded whole, so an unlabeled
        login is hidden too."""
        secret, entrance = "Kq7UnlabeledVendorSecret42", "x9EntranceToken"
        script = INSTALLER.replace("exit 0\n", f'echo "aaPanel Internet Address: https://203.0.113.7:7800/{entrance}"\n'
                                               f'echo "{secret}"\necho "login with {secret}" >&2\nexit 0\n')
        self.write("installers.json", {self.url: script})
        code, result, run = self.run_install(ops=None)
        self.assertEqual((code, result["outcome"]), (0, "installed"), run.stderr)
        self.assertIn("Running the aaPanel installer with its output suppressed", run.stderr)
        self.assert_absent((secret, entrance, "S3cretFromVendor", "203.0.113.7"), run, result)

    # --- the gate -----------------------------------------------------------------

    def test_without_the_vendor_tool_the_setter_never_runs(self):
        (self.tools / "bt").unlink()  # aaPanel's bt command is not installed
        code, result, run = self.run_install(ops=None)
        self.assertEqual((code, result["outcome"]), (0, "installed"), run.stderr)
        self.assertIn("the panel's bt command was not found", run.stderr)
        self.assertIn("access setup skipped because aaPanel's own tool is missing", run.stderr)
        self.assertFalse(self.dssa("aapanel-password").exists(), "no unused credential is created")
        self.assertFalse(self.dssa("aapanel-access.json").exists())
        self.assertEqual(self.state_text("loopback_calls.txt"), "")

    def test_the_gate_needs_only_the_vendor_tool_not_a_release_or_file_hash(self):
        """2026-12-02: aaPanel republished 8.0.8 with a new tools.py and the
        earlier exact-hash pin refused a correct Ubuntu 24.04 install. The
        tool's presence decides; every result is checked afterwards."""
        self.prepare_panel()

        def gate():
            result = self.bash('_aapanel_gate && printf "%s|%s\\n" "$AAPANEL_BT" "$AAPANEL_OPS"')
            return result.returncode, result.stdout.strip(), result.stderr

        for os_id, version in (("ubuntu", "24.04"), ("debian", "13"), ("almalinux", "10.3"), ("rocky", "10.2"),
                               ("ubuntu", "22.04"), ("almalinux", "10.4")):
            with self.subTest(os=os_id, version=version):
                self.os(os_id, version)
                self.assertEqual(gate()[:2], (0, f"{self.wrapper.resolve()}|5,6,28"), "the resolved absolute wrapper")
        self.panel("tools.py").write_text(TOOLS_PY + "\n# republished by the vendor\n")
        self.assertEqual(gate()[0], 0, "a changed tools.py is accepted")
        self.panel("tools.py").unlink()
        code, _, err = gate()
        self.assertEqual(code, 1)
        self.assertIn("tools.py was not found", err)

    def test_a_republished_build_gets_its_login_set_verified_and_published(self):
        """The ultahost-server1 case: Ubuntu 24.04, aaPanel 8.0.8 with a
        different tools.py than the lab's. Access is set and checked."""
        tools = TOOLS_PY + "\n# 2026-12-02 republished tools.py\n"
        self.assertIn(shlex.quote(TOOLS_PY), INSTALLER)
        self.write("installers.json", {self.url: INSTALLER.replace(shlex.quote(TOOLS_PY), shlex.quote(tools))})
        code, result, run = self.run_install()
        self.assertEqual(self.panel("tools.py").read_text(), tools, "the vendor's file differs from the lab's")
        self.assertEqual((code, result["outcome"]), (0, "installed"), run.stderr)
        self.assertTrue(self.record()["published"], run.stderr)
        self.assertRegex(self.password(), r"^[A-Za-z0-9]{24}$")
        self.assertNotIn("access setup skipped", run.stderr)

    def test_a_gate_miss_clears_stale_published_details(self):
        self.reset_storage()
        (self.tools / "bt").unlink()
        self.dssa("aapanel-access.json").write_text('{"published": true, "access": {"port": 8083}}')
        result = self.bash("aapanel_configure_access")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("cleared a stale access record", result.stderr)
        self.assertFalse(self.dssa("aapanel-access.json").exists())
        self.assertEqual(self.state_text("bt_argv.txt"), "")

    def test_a_gate_miss_refuses_when_the_stale_record_cannot_be_cleared(self):
        self.reset_storage()
        (self.tools / "bt").unlink()
        self.dssa("aapanel-access.json").mkdir()
        result = self.bash("aapanel_configure_access")
        self.assertEqual(result.returncode, 1)
        self.assertIn("cannot clear a stale access record; refusing", result.stderr)

    # --- success ------------------------------------------------------------------

    def test_success_sets_and_reads_back_every_field_and_keeps_the_secret_on_the_server(self):
        code, result, run = self.run_install()
        self.assertEqual((code, result["outcome"]), (0, "installed"), run.stderr)
        password = self.password()
        self.assertRegex(password, r"^[A-Za-z0-9]{24}$")
        self.assertEqual(self.dssa("aapanel-password").stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.state_text("bt_password_received").split(), [password], "fed on stdin")
        self.assertEqual(self.state_text("bt_tty.txt"), "", "stdin is not a terminal")
        self.assertEqual(self.state_text("bt_not_session_leader.txt"), "", "each op runs in its own session")
        argv = self.state_text("bt_argv.txt").split()
        wrapper = str(self.wrapper.resolve())
        self.assertEqual(argv, [wrapper, "6", wrapper, "5", wrapper, "28"], "the verified absolute wrapper")
        self.assertEqual(self.state_text("bt_8_called"), "", "bt 8 is never called")
        record = self.record()
        self.assertEqual(record["verified"], {"port": True, "entrance": True, "username": True,
                                              "endpoint": True, "password": False})
        self.assertTrue(record["published"], "the verified vendor-selected port is published")
        self.assertEqual(record["access"], VENDOR_ACCESS)
        self.assertNotIn("withheld", record)
        self.assertIn("the panel uses its vendor-selected port (bt 8 is not run)", run.stderr)
        self.assertIn("the panel page answers on loopback (https)", run.stderr)
        self.assertIn("the password is set but unconfirmed until a login", run.stderr)
        calls = self.state_text("loopback_calls.txt")
        self.assertIn("-A Mozilla/5.0", calls)
        self.assertIn("--max-redirs 0", calls)
        self.assertNotIn(" -L", calls)
        self.assertTrue(calls.strip().endswith("https://127.0.0.1:19025/aapanel"), "the read-back port and entrance")
        self.assertNotIn("New password", run.stdout + run.stderr, "vendor output discarded")
        self.assertNotIn(PAGE, run.stdout + run.stderr, "response body discarded")
        self.assertEqual(list(self.dssa("").glob(".aapanel-probe.*")), [], "probe bodies removed")
        self.assert_absent((password, "/vendorEntry1", "vendorusr", "S3cretFromVendor"), run, result)

    def test_an_entry_listing_bt_8_still_never_calls_it(self):
        code, result, run = self.run_install(ops="5,6,28,8")
        self.assertEqual(code, 0, run.stderr)
        self.assertEqual(self.state_text("bt_8_called"), "")
        self.assertNotIn("8", self.state_text("bt_argv.txt").split())

    # --- configuration failures ---------------------------------------------------

    def test_an_exit_zero_entrance_refusal_fails_without_a_probe(self):
        code, result, run = self.run_install(mode="refuse")
        self.assertNotEqual(code, 0)
        self.assertNotEqual(result["outcome"], "installed")
        self.assertIn("aapanel: entrance read-back does not show /aapanel", run.stderr)
        self.assertNotIn("setting error", run.stdout + run.stderr, "vendor output discarded")
        self.assertEqual(self.state_text("loopback_calls.txt"), "", "no probe on a wrong entrance")
        record = self.record()
        self.assertFalse(record["published"])
        self.assertIn("entrance", record["withheld"])
        self.assertTrue(self.dssa("aapanel-password").exists(), "kept: the panel may already use it")
        self.assert_absent((self.password(), "/vendorEntry1"), run, result)

    def test_an_exit_zero_username_refusal_fails(self):
        code, result, run = self.run_install(mode="refuse6")
        self.assertNotEqual(code, 0)
        self.assertIn("aapanel: username read-back does not show aapanel", run.stderr)
        self.assertFalse(self.record()["verified"]["username"])
        self.assert_absent(("vendorusr",), run, result)

    def test_a_malformed_port_fails_closed(self):
        for port in ("80\n83\n", "abc\n", "70000\n", "", "08083\n", "010\n", "0\n", "80\x0083\n", "8083\r\n"):
            with self.subTest(port=port):
                self.reset_storage()
                self.prepare_panel(port=port)
                result = self.hook()
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("aapanel: port read-back is missing or malformed", result.stderr)
                self.assertEqual(self.state_text("loopback_calls.txt"), "", "no probe without a port")
                self.assertFalse(self.record()["published"])

    def test_any_verified_port_is_published_as_read_back(self):
        self.reset_storage()
        self.prepare_panel(port="8083\n")
        result = self.hook()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.record()["access"], {**VENDOR_ACCESS, "port": 8083})

    def test_nul_tainted_fields_are_rejected(self):
        """bash drops NUL bytes when reading, so "/aap<NUL>anel" would read
        as /aapanel and "80<NUL>83" as 8083 without the byte check."""
        self.reset_storage()
        self.prepare_panel(port="80\x0083\n")
        self.assertEqual(self.bash("_aapanel_read_field port.pl '^[1-9][0-9]{0,4}$'").returncode, 1)
        (self.panel("data/admin_path.pl")).write_bytes(b"/aap\x00anel")
        self.assertEqual(self.bash("_aapanel_read_field admin_path.pl '^/[A-Za-z0-9_-]{1,64}$'").returncode, 1)
        (self.panel("data/admin_path.pl")).write_bytes(b"/aapanel")
        self.assertEqual(self.bash("_aapanel_read_field admin_path.pl '^/[A-Za-z0-9_-]{1,64}$'").stdout.strip(), "/aapanel")
        # The whole hook: bt 28 writes a NUL-tainted entrance.
        (self.state / "bt_mode").write_text("nul")
        self.prepare_panel()
        result = self.hook()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("entrance read-back does not show /aapanel", result.stderr)
        self.assertFalse(self.record()["verified"]["entrance"])

    # --- readiness ----------------------------------------------------------------

    def test_an_empty_marker_refuses_before_any_change(self):
        self.reset_storage()
        self.prepare_panel()
        result = self.bash(f"{self.gate()}\nDSSA_AAPANEL_PAGE_MARKER=''\naapanel_configure_access")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("no observed aaPanel page marker is recorded; refusing before any change", result.stderr)
        self.assertEqual(self.state_text("bt_argv.txt"), "", "zero setter calls")
        self.assertFalse(self.dssa("aapanel-password").exists(), "no password created")
        self.assertFalse(self.dssa("aapanel-access.json").exists())
        self.assertEqual(self.state_text("loopback_calls.txt"), "", "no probe")

    def test_the_shipped_marker_is_the_observed_title(self):
        result = self.bash('printf "%s" "$DSSA_AAPANEL_PAGE_MARKER"')
        self.assertEqual(result.stdout, "<title>aaPanel Linux panel</title>")

    def test_a_partial_200_with_a_curl_error_is_not_ready(self):
        self.reset_storage()
        self.prepare_panel()
        self.loopback({"code": 200, "body": PAGE, "exit": 18})
        result = self.hook(deadline=1)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("last HTTP 200, curl status 18, aaPanel page: yes", result.stderr)
        self.assertFalse(self.record()["verified"]["endpoint"])

    def test_the_probe_ignores_proxies_and_curl_config(self):
        self.reset_storage()
        self.prepare_panel()
        home = self.root / "curlhome"
        home.mkdir()
        (home / ".curlrc").write_text("proxy = http://198.51.100.9:3128\n")
        env = ("export http_proxy=http://198.51.100.9:3128 https_proxy=http://198.51.100.9:3128 "
               f"HTTPS_PROXY=http://198.51.100.9:3128 ALL_PROXY=http://198.51.100.9:3128 CURL_HOME={home}")
        result = self.bash(f"{env}\n{self.gate()}\naapanel_configure_access")
        self.assertEqual(result.returncode, 0, result.stderr)
        call = self.state_text("loopback_calls.txt").splitlines()[0].split()
        self.assertEqual(call[0], "-q", "-q must come first to skip .curlrc")
        self.assertIn("--noproxy", call)
        self.assertEqual(call[call.index("--noproxy") + 1], "*")
        self.assertEqual(call[call.index("--proto") + 1], "=https")
        self.assertEqual(self.state_text("loopback_proxy_env.txt"), "", "proxy and CURL_HOME variables cleared")

    def test_a_lowercase_mention_is_not_the_page_marker(self):
        self.reset_storage()
        self.prepare_panel()
        self.loopback({"code": 200, "body": "<title>another app</title> powered by aapanel"})
        result = self.hook(deadline=1)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("aaPanel page: no", result.stderr)


    def test_a_wrong_application_answering_200_is_not_ready(self):
        self.reset_storage()
        self.prepare_panel()
        self.loopback({"code": 200, "body": "<title>Welcome to nginx</title>"})
        result = self.hook(deadline=1)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("no aaPanel page on loopback within 1s (last HTTP 200, curl status 0, aaPanel page: no)", result.stderr)
        self.assertNotIn("nginx", result.stderr, "body discarded")
        self.assertFalse(self.record()["verified"]["endpoint"])

    def test_a_redirect_is_not_followed_or_accepted(self):
        self.reset_storage()
        self.prepare_panel()
        self.loopback({"code": 302, "body": "aaPanel moved"})
        result = self.hook(deadline=1)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("last HTTP 302", result.stderr)

    def test_the_check_waits_for_the_panel_restart(self):
        self.reset_storage()
        self.prepare_panel()
        self.loopback({"code": 0}, {"code": 404, "body": "404 Not Found"}, {"code": 200, "body": PAGE})
        result = self.hook(deadline=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.state_text("loopback_calls.txt").splitlines()), 3)
        self.assertTrue(self.record()["verified"]["endpoint"])

    def test_the_check_gives_up_at_its_deadline(self):
        self.reset_storage()
        self.prepare_panel()
        self.loopback({"code": 0})
        result = self.hook(deadline=1)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("no aaPanel page on loopback within 1s (last HTTP 000", result.stderr)
        self.assertGreaterEqual(len(self.state_text("loopback_calls.txt").splitlines()), 2, "it retried")
        self.assertFalse(self.record()["verified"]["endpoint"])

    # --- the username read-back ---------------------------------------------------

    def test_the_username_read_back_is_read_only_and_fails_closed(self):
        self.prepare_panel(username="aapanel")
        db = self.panel("data/default.db")
        before = hashlib.sha256(db.read_bytes()).hexdigest()
        result = self.bash("_aapanel_read_username")
        self.assertEqual((result.returncode, result.stdout.strip()), (0, "aapanel"), result.stderr)
        self.assertEqual(hashlib.sha256(db.read_bytes()).hexdigest(), before, "database unchanged")
        self.assertEqual(sorted(p.name for p in db.parent.glob("default.db*")), ["default.db"], "no journal files")

        def bad(setup):
            self.prepare_panel(username="aapanel")
            setup()
            return self.bash("_aapanel_read_username").returncode

        def sql(statement):
            def run():
                c = sqlite3.connect(db)
                c.execute(statement)
                c.commit()
                c.close()
            return run

        def link():
            (self.root / "elsewhere.db").write_bytes(db.read_bytes())
            db.unlink()
            db.symlink_to(self.root / "elsewhere.db")

        cases = {"missing database": db.unlink, "not a database": lambda: db.write_text("garbage"),
                 "linked database": link, "no users table": sql("drop table users"),
                 "no row 1": sql("delete from users where id = 1"),
                 "NULL username": sql("update users set username = NULL where id = 1"),
                 "unexpected characters": sql("update users set username = 'a b;c' where id = 1"),
                 "a binary value": sql("update users set username = x'00ff' where id = 1"),
                 "too short": sql("update users set username = 'ab' where id = 1"),
                 "NUL inside": sql("update users set username = 'aap' || char(0) || 'anel' where id = 1")}
        for name, setup in cases.items():
            with self.subTest(case=name):
                self.assertEqual(bad(setup), 1)

    # --- storage and retry --------------------------------------------------------

    def test_a_retry_reuses_the_stored_password_without_rotating_it(self):
        self.reset_storage()
        self.prepare_panel()
        first = self.hook()
        self.assertEqual(first.returncode, 0, first.stderr)
        password = self.password()
        second = self.hook()
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(self.password(), password, "not rotated")
        self.assertIn("reusing the stored password", second.stderr)
        self.assertEqual(self.state_text("bt_password_received").split(), [password, password])
        for run in (first, second):
            self.assertNotIn(password, run.stdout + run.stderr)

    def test_unsafe_or_malformed_existing_storage_is_refused_without_rotation(self):
        good = "A" * 24 + "\n"
        cases = {"group-readable": (good, 0o644), "malformed": ("short\n", 0o600),
                 "two lines": (good + "B" * 24 + "\n", 0o600), "empty": ("", 0o600), "hard link": (good, 0o600)}
        for name, (content, mode) in cases.items():
            with self.subTest(case=name):
                self.reset_storage()
                path = self.dssa("aapanel-password")
                path.write_text(content)
                path.chmod(mode)
                if name == "hard link":
                    (self.root / "linked-copy").unlink(missing_ok=True)
                    (self.root / "linked-copy").hardlink_to(path)
                result = self.hook()
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("the stored password file is unsafe or malformed; refusing", result.stderr)
                self.assertEqual(path.read_text(), content, "not rewritten")
                self.assertEqual(self.state_text("bt_argv.txt"), "", "bt was not called")

    def test_a_symlinked_password_file_is_refused(self):
        self.reset_storage()
        (self.root / "elsewhere").write_text("x\n")
        self.dssa("aapanel-password").symlink_to(self.root / "elsewhere")
        result = self.hook()
        self.assertEqual(result.returncode, 1)
        self.assertIn("the stored password file is unsafe or malformed; refusing", result.stderr)
        self.assertEqual((self.root / "elsewhere").read_text(), "x\n", "never followed")

    def test_an_unsafe_folder_is_refused(self):
        self.prepare_panel()
        for name in ("wide", "symlink"):
            with self.subTest(case=name):
                folder = self.root / "root/.dssa"
                if folder.is_symlink():
                    folder.unlink()
                elif folder.exists():
                    folder.rmdir()
                if name == "wide":
                    folder.mkdir(mode=0o755)
                    folder.chmod(0o755)
                else:
                    (self.root / "target-dir").mkdir(mode=0o700, exist_ok=True)
                    folder.symlink_to(self.root / "target-dir")
                result = self.hook()
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("/root/.dssa is not a private folder of this user; refusing", result.stderr)
                self.assertEqual(self.state_text("bt_argv.txt"), "")

    def test_a_stale_published_record_does_not_survive_a_failed_attempt(self):
        for mode in ("fail", "refuse"):
            with self.subTest(mode=mode):
                self.reset_storage()
                self.prepare_panel()
                self.dssa("aapanel-access.json").write_text(json.dumps(
                    {"published": True, "access": {"port": 8083, "path": "/aapanel", "username": "aapanel"}}))
                (self.state / "bt_mode").write_text(mode)
                result = self.hook()
                self.assertEqual(result.returncode, 1, result.stderr)
                if mode == "fail":
                    self.assertIn("aapanel: setting the username failed", result.stderr)
                    self.assertFalse(self.dssa("aapanel-access.json").exists(), "the stale record is gone")
                else:
                    self.assertFalse(self.record()["published"])
                    self.assertNotIn("access", self.record())

    # --- verify, adopt and publication --------------------------------------------

    def test_verify_and_adopt_never_call_the_setter(self):
        self.prepare_panel()
        definition = shlex.quote(json.dumps(load("aapanel")))
        result = self.bash(f"""{self.gate()}
verify_component apt {definition} apt-vendor-installer || exit 80
begin_transaction {PLAN_A} apt '[]' || exit 90
adopt_component {PLAN_A} apt {definition} apt-vendor-installer || exit 81""")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('"outcome":"verified"', result.stdout.replace(" ", ""))
        self.assertIn('"outcome":"adopted"', result.stdout.replace(" ", ""))
        self.assertEqual(self.state_text("bt_argv.txt"), "", "bt was not called")
        self.assertEqual(self.state_text("loopback_calls.txt"), "", "no probe")
        self.assertFalse((self.root / "root/.dssa").exists(), "nothing written")

    def test_access_details_are_published_only_when_every_check_passes(self):
        def record(*flags):
            result = self.bash("_aapanel_access_record " + " ".join(flags))
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)

        full = record("true", "true", "true", "true", "19025")
        self.assertTrue(full["published"])
        self.assertEqual(full["access"], VENDOR_ACCESS)
        self.assertFalse(full["verified"]["password"], "a page response never verifies the password")
        names = ("port", "entrance", "username", "endpoint")
        for i, name in enumerate(names):
            with self.subTest(withheld=name):
                flags = ["true"] * 4
                flags[i] = "false"
                partial = record(*flags, "19025")
                self.assertFalse(partial["published"])
                self.assertNotIn("access", partial)
                self.assertEqual(partial["withheld"], [name])

    # --- the run summary (saved run report) -------------------------------------

    def attach(self, results):
        """apply.sh's step that copies the published login into the results."""
        run = self.bash(f"source {shlex.quote(str(APPLY))}\n{self.gate()}\n"
                        f"_apply_attach_panel_access {shlex.quote(json.dumps(results))}")
        self.assertEqual(run.returncode, 0, run.stderr)
        return json.loads(run.stdout)

    def test_the_vendor_selected_port_reaches_the_run_summary(self):
        code, result, run = self.run_install()
        self.assertEqual((code, result["outcome"]), (0, "installed"), run.stderr)
        other = {"component": "nginx", "outcome": "installed"}
        attached = self.attach([result, other])
        self.assertEqual(attached[0]["access"], VENDOR_ACCESS)
        self.assertEqual(attached[1], other, "only aaPanel's result changes")
        html = self.html(attached[0])
        self.assertIn("https://203.0.113.5:19025/aapanel", html)
        self.assertIn("<code>aapanel</code>", html)
        self.assert_absent((self.password(), "/vendorEntry1", "vendorusr", "S3cretFromVendor"), run, attached[0])

    def test_failed_verification_withholds_the_login_from_the_summary(self):
        for mode in ("refuse", "refuse6"):
            with self.subTest(mode=mode):
                self.reset_storage()
                self.prepare_panel()
                (self.state / "bt_mode").write_text(mode)
                self.assertEqual(self.hook().returncode, 1)
                self.assertFalse(self.record()["published"])
                # Even a result claiming "installed" gets nothing attached.
                attached = self.attach([{"component": "aapanel", "outcome": "installed"}])
                self.assertNotIn("access", attached[0])

    def test_a_panel_without_https_is_withheld(self):
        self.reset_storage()
        self.prepare_panel()
        self.panel("data/ssl.pl").unlink()
        result = self.hook()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("the panel does not use HTTPS; access details withheld", result.stderr)
        self.assertEqual((self.record()["published"], self.record()["withheld"]), (False, ["endpoint"]))
        self.assertNotIn("access", self.attach([{"component": "aapanel", "outcome": "installed"}])[0])

    def test_only_an_installed_result_and_an_intact_record_are_attached(self):
        self.reset_storage()
        self.prepare_panel()
        self.assertEqual(self.hook().returncode, 0)
        for outcome in ("verified", "adopted", "failed_rolled_back", "undone_all_or_nothing"):
            with self.subTest(outcome=outcome):
                self.assertNotIn("access", self.attach([{"component": "aapanel", "outcome": outcome}])[0])
        good = self.record()
        tampered = (
            {**good, "verified": {**good["verified"], "endpoint": False}},
            {**good, "access": {**VENDOR_ACCESS, "scheme": "http"}},
            {**good, "access": {**VENDOR_ACCESS, "port": "19025"}},
            {**good, "access": {**VENDOR_ACCESS, "port": 70000}},
            {**good, "access": {**VENDOR_ACCESS, "path": "/vendorEntry1"}},
            {**good, "access": {**VENDOR_ACCESS, "username": "root"}},
            {**good, "published": False},
        )
        installed = [{"component": "aapanel", "outcome": "installed"}]
        for record in tampered:
            with self.subTest(record=json.dumps(record)[:60]):
                self.dssa("aapanel-access.json").write_text(json.dumps(record))
                self.assertNotIn("access", self.attach(installed)[0])
        extra = {**good, "access": {**VENDOR_ACCESS, "password": "leaked"}}
        self.dssa("aapanel-access.json").write_text(json.dumps(extra))
        self.assertEqual(self.attach(installed)[0]["access"], VENDOR_ACCESS, "extra fields are dropped")
        self.dssa("aapanel-access.json").write_text(f"{json.dumps(good)}\n{json.dumps(good)}\n")
        self.assertEqual(self.attach(installed), installed, "multiple JSON records are ignored")
        self.dssa("aapanel-access.json").unlink()
        target = self.state / "elsewhere.json"
        target.write_text(json.dumps(good))
        self.dssa("aapanel-access.json").symlink_to(target)
        self.assertNotIn("access", self.attach(installed)[0], "a symlinked record is ignored")

    def test_bt_8_is_never_used_and_8083_is_not_claimed(self):
        result = self.bash('printf "%s\\n" "$DSSA_AAPANEL_OPS"')
        self.assertEqual(result.stdout.strip(), "5,6,28", "bt 8 (port and vendor firewall changes) is never run")
        for variant in load("aapanel")["variants"]:
            self.assertNotIn(8083, variant["conflicts"]["tcp_ports"])

    # --- "Set up panel access" for an installed panel (runner_access) ------------

    RUNNER = Path(__file__).resolve().parents[2] / "backend/linux/engine/runner.sh"

    def installed_run(self, results=None):
        state = self.root / "var/lib/dssa"
        for folder, mode in ((state, 0o711), (state / "runs", 0o700), (state / "runs" / PLAN_A, 0o700)):
            folder.mkdir(parents=True, exist_ok=True)
            folder.chmod(mode)
        results = results if results is not None else [{"component": "aapanel", "outcome": "installed"},
                                                       {"component": "swap", "outcome": "verified"}]
        (state / "runs" / PLAN_A / "summary.json").write_text(json.dumps({"status": "completed", "results": results}))
        return state / "runs" / PLAN_A / "summary.json"

    def public_key(self):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        self.share_key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        return self.share_key.public_key().public_bytes(serialization.Encoding.PEM,
                                                        serialization.PublicFormat.SubjectPublicKeyInfo).decode()

    def access_run(self, pub=""):
        stubs = "dssa_require_commands() { return 0; }\n"
        return self.bash(f"{self.gate(deadline=1)}\nsource {shlex.quote(str(self.RUNNER))}\n{stubs}"
                         f"runner_access {PLAN_A} {shlex.quote(pub)}")

    def emitted(self, stdout):
        import base64
        import re
        return {name: base64.b64decode(data) for name, data in re.findall(r"(?m)^DSSA_FILE (\S+) (\S+)$", stdout)}

    def opened(self, blob):
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding
        return self.share_key.decrypt(blob, padding.OAEP(mgf=padding.MGF1(hashes.SHA256()),
                                                         algorithm=hashes.SHA256(), label=None)).decode()

    def test_access_setup_on_an_installed_panel_publishes_the_login_and_seals_the_password(self):
        self.reset_storage()
        summary = self.installed_run()
        result = self.access_run(self.public_key())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("DSSA_EXIT 0", result.stdout)
        files = self.emitted(result.stdout)
        self.assertEqual(sorted(files), ["panel-secret.enc", "summary.json"])
        report = json.loads(files["summary.json"])
        aapanel = next(r for r in report["results"] if r["component"] == "aapanel")
        self.assertEqual(aapanel["access"], {"scheme": "https", "port": 19025, "path": "/aapanel", "username": "aapanel"})
        self.assertEqual(json.loads(summary.read_text()), report, "the server's own report is updated too")
        self.assertEqual(self.opened(files["panel-secret.enc"]), self.password())
        self.assertNotIn(self.password(), result.stdout + result.stderr)
        self.assertEqual(self.dssa("aapanel-password").stat().st_mode & 0o777, 0o600)

    def test_access_setup_reuses_a_stored_password_never_rotates_it(self):
        self.reset_storage()
        stored = "Ab12Cd34Ef56Gh78Ij90Kl12"
        self.dssa("aapanel-password").write_text(stored + "\n")
        self.dssa("aapanel-password").chmod(0o600)
        self.installed_run()
        result = self.access_run(self.public_key())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.dssa("aapanel-password").read_text(), stored + "\n")
        self.assertEqual(self.opened(self.emitted(result.stdout)["panel-secret.enc"]), stored)

    def test_access_setup_refuses_a_run_without_an_installed_panel(self):
        self.reset_storage()
        for results in ([{"component": "swap", "outcome": "verified"}],
                        [{"component": "aapanel", "outcome": "failed_rolled_back"}]):
            with self.subTest(results=results):
                self.installed_run(results)
                result = self.access_run()
                self.assertIn("DSSA_EXIT 2", result.stdout)
                self.assertIn("installed no panel", result.stderr)
                self.assertEqual(self.state_text("bt_argv.txt"), "", "nothing was changed")

    def test_access_setup_that_cannot_be_verified_publishes_nothing(self):
        self.reset_storage()
        summary = self.installed_run()
        before = summary.read_text()
        self.loopback({"code": 404, "body": "not the panel"})
        result = self.access_run(self.public_key())
        self.assertIn("DSSA_EXIT 3", result.stdout)
        self.assertIn("could not be set up and verified", result.stderr)
        self.assertEqual(self.emitted(result.stdout), {}, "no report change and no password link")
        self.assertEqual(summary.read_text(), before)

if __name__ == "__main__":
    unittest.main()
