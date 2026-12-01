"""aaPanel dnf installer disclosure: the observed SELinux and firewalld
changes are shown in the plan before approval and must be accepted by
typing "aapanel-host-changes", in the command line and the web UI alike.

The disclosure is part of the plan document, so the acceptance is bound to
the plan's hash in the same way as the approval itself.
"""

import contextlib
from datetime import datetime, timezone
import copy
import io
import json
import shlex
import tempfile
import threading
import types
import unittest
from unittest import mock

import main
from bridge.components import approval, contracts
from bridge.components.approval import ApprovalError
from bridge.components.plan import PlanError, definition_digest, validate_plan_document
from bridge.components.risk import risky_steps
from bridge.webui import app as webui_app
from tests.backend.test_components import load
from tests.backend.test_journal_rollback import ROOT
from tests.backend.test_multi_component_plan import make_definition, plan as multi_plan, write_definitions
from tests.backend.test_panels import PanelServer

ACK = "aapanel-host-changes"


def plan_of(entry, target="alma10"):
    """A plan made with --allow-draft on a lab target: the draft panel step
    is runnable with action INSTALL (the planner alone holds it as REVIEW)."""
    step = dict(entry, action="INSTALL")
    return {"runnable": [entry["component"]], "steps": [step], "target": {"target_id": target},
            "allow_draft": True}


class DisclosurePlanTests(PanelServer):

    def dnf_entry(self):
        self.os("almalinux", "10.3")
        return self.plan_with("aapanel", "dnf")

    def test_the_dnf_plan_shows_the_observed_host_changes_before_approval(self):
        entry = self.dnf_entry()
        self.assertEqual(entry["decision"], "INSTALL", entry["reasons"])
        self.assertEqual((entry["variant_id"], entry["support"]),
                         ("almalinux103-vendor-installer", "supported"), "promoted 2026-11-30")
        disclosure = entry["details"]["disclosure"]
        self.assertIn("SELinux from Enforcing to Permissive", disclosure)
        self.assertIn("firewalld ports 20, 21, 22, 80, 443, the panel port and 39000-40000/tcp", disclosure)
        self.assertIn(f"Host changes by the vendor installer (accept them separately at approval): {disclosure}",
                      entry["reasons"])

    def test_the_verified_apt_plan_carries_its_disclosure(self):
        # Panel hold closure (2026-12-01): the supported apt variant states
        # what was observed on Ubuntu and needs the same typed acceptance.
        self.os("ubuntu", "24.04")
        entry = self.plan_with("aapanel", "apt")
        disclosure = load("aapanel")["variants"][0]["install_disclosure"]
        self.assertEqual((entry["variant_id"], entry["support"]), ("ubuntu2404-vendor-installer", "supported"))
        self.assertEqual(entry["details"], {"panel": "aapanel", "reversible": False, "disclosure": disclosure})
        self.assertIn(f"Host changes by the vendor installer (accept them separately at approval): {disclosure}",
                      entry["reasons"])
        self.assertEqual([n for n, _, _ in risky_steps(plan_of(entry, "ubuntu24"))], ["aapanel", ACK])

    def test_the_apt_draft_fallback_has_no_disclosure(self):
        self.os("debian", "13")
        entry = self.plan_with("aapanel", "apt")
        self.assertEqual((entry["variant_id"], entry["support"]), ("apt-vendor-installer", "draft"))
        self.assertEqual(entry["details"], {"panel": "aapanel", "reversible": False})
        self.assertEqual([n for n, _, _ in risky_steps(plan_of(entry, "ubuntu24"))], ["aapanel"])

    def test_the_acceptance_is_a_separate_typed_confirmation(self):
        steps = risky_steps(plan_of(self.dnf_entry()))
        self.assertEqual([n for n, _, _ in steps], ["aapanel", ACK])
        _, what, warnings = steps[1]
        self.assertEqual(what, "accept these host changes by the vendor installer")
        self.assertIn("SELinux from Enforcing to Permissive", warnings[0])

    def test_the_plan_document_check_accepts_only_a_clean_disclosure(self):
        disclosure = self.dnf_entry()["details"]["disclosure"]
        with tempfile.TemporaryDirectory() as tmp:
            write_definitions(tmp, [make_definition("alpha")])
            document = multi_plan(tmp, ["alpha"])
        (index,) = [i for i, st in enumerate(document["steps"]) if st["action"] == "INSTALL"]

        def check(details):
            d = copy.deepcopy(document)
            d["steps"][index]["details"] = details
            validate_plan_document(d)

        base = {"panel": "aapanel", "reversible": False}
        check(base)
        check({**base, "disclosure": disclosure})
        for name, details in {"too short": {**base, "disclosure": "too short"},
                              "markup": {**base, "disclosure": "x" * 20 + "<script>"},
                              "not text": {**base, "disclosure": ["a list"]},
                              "unknown key": {**base, "disclosure": disclosure, "other": "x"}}.items():
            with self.subTest(case=name):
                with self.assertRaises(PlanError):
                    check(details)

    def test_both_validators_refuse_a_bad_or_misplaced_disclosure(self):
        definition = load("aapanel")
        for bad in ("too short", "It's observed: SELinux off and ports opened by it.", "x" * 501):
            with self.subTest(text=bad[:20]):
                broken = copy.deepcopy(definition)
                broken["variants"][1]["install_disclosure"] = bad
                with self.assertRaises(contracts.DefinitionError):
                    contracts.parse_component_definition(broken, expected_id="aapanel")
                result = self.bash(f"validate_component_definition {shlex.quote(json.dumps(broken))}")
                self.assertNotEqual(result.returncode, 0)
        git = copy.deepcopy(load("git"))
        git["variants"][0]["install_disclosure"] = "A non-panel component discloses host changes here."
        with self.assertRaises(contracts.DefinitionError):
            contracts.parse_component_definition(git, expected_id="git")
        self.assertNotEqual(self.bash(f"validate_component_definition {shlex.quote(json.dumps(git))}").returncode, 0)
        result = self.bash(f"validate_component_definition {shlex.quote(json.dumps(definition))}")
        self.assertEqual(result.returncode, 0, result.stderr)
        contracts.parse_component_definition(definition, expected_id="aapanel")

    def test_a_malformed_detection_is_rejected_before_its_state_is_read(self):
        for detection in ("panel_present", ["panel_present"], None, 7):
            with self.subTest(detection=detection):
                broken = copy.deepcopy(load("aapanel"))
                broken["variants"][1]["detection"] = detection
                with self.assertRaises(contracts.DefinitionError):
                    contracts.parse_component_definition(broken, expected_id="aapanel")
                result = self.bash(f"validate_component_definition {shlex.quote(json.dumps(broken))}")
                self.assertNotEqual(result.returncode, 0)

    # --- preflight ---------------------------------------------------------------

    def validated_preflight(self, entry, *, target="alma10", package_manager="dnf", details=..., omit_details=False):
        step = {
            "component": entry["component"],
            "variant_id": entry["variant_id"],
            "support": entry["support"],
            "decision": entry["decision"],
            "action": "INSTALL",
            "reasons": list(entry["reasons"]),
            "package_manager": package_manager,
            "planning_only": True,
            "execution_allowed": False,
            "added_as_dependency": False,
            "depends_on": [],
            "blocked_by": [],
        }
        if not omit_details:
            step["details"] = entry["details"] if details is ... else details
        now = datetime.now(timezone.utc).replace(microsecond=0)
        host_key = "SHA256:" + "A" * 43
        defs_dir = ROOT / "definitions/components"
        plan = {
            "schema_version": "1.0",
            "plan_id": "11111111-1111-4111-8111-111111111111",
            "created_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "target": {"target_id": target, "host_key_sha256": host_key},
            "allow_draft": True,
            "package_manager": package_manager,
            "selection": [entry["component"]],
            "definitions": {entry["component"]: definition_digest(defs_dir / f"{entry['component']}.json")},
            "steps": [step],
            "runnable": [entry["component"]],
            "held": [],
            "planning_only": True,
            "execution_allowed": False,
            "operation": "install",
            "all_or_nothing": False,
            "templates": {},
        }
        validate_plan_document(plan)
        plan_bytes = json.dumps(plan).encode("utf-8")
        return approval.preflight_plan(plan_bytes, [host_key], now=now, definitions_dir=defs_dir)

    def test_preflight_requires_the_variant_disclosure_and_matching_panel_details(self):
        entry = self.dnf_entry()
        good = entry["details"]
        ok = self.validated_preflight(entry)
        self.assertTrue(ok["passed"], ok["issues"])
        self.assertTrue(ok["requires_approval"])

        message = "Installer host-change disclosure does not match the definition: aapanel"
        absent = self.validated_preflight(entry, omit_details=True)
        self.assertFalse(absent["passed"])
        self.assertIn(message, absent["issues"])

        cases = {
            "missing disclosure": {"panel": "aapanel", "reversible": False},
            "altered disclosure": {**good, "disclosure": good["disclosure"].replace("Permissive", "Enforcing still")},
            "wrong panel id": {**good, "panel": "otherpanel"},
        }
        for name, details in cases.items():
            with self.subTest(case=name):
                result = self.validated_preflight(entry, details=details)
                self.assertFalse(result["passed"])
                self.assertIn(message, result["issues"])

    def test_preflight_accepts_apt_without_disclosure_and_rejects_unexpected_disclosure(self):
        disclosure = self.dnf_entry()["details"]["disclosure"]
        self.os("ubuntu", "24.04")
        apt = self.plan_with("aapanel", "apt")

        ok = self.validated_preflight(apt, target="ubuntu24", package_manager="apt")
        self.assertTrue(ok["passed"], ok["issues"])
        self.assertTrue(ok["requires_approval"])

        bad = self.validated_preflight(
            apt, target="ubuntu24", package_manager="apt",
            details={**apt["details"], "disclosure": disclosure},
        )
        self.assertFalse(bad["passed"])
        self.assertIn("Installer host-change disclosure does not match the definition: aapanel", bad["issues"])

    # --- the command line --------------------------------------------------------

    def cli_approve(self, plan, answers):
        approve = mock.Mock(return_value={"approved_by": "vivek", "expires_at": "2026-11-28T11:00:00Z"})
        with mock.patch.multiple(main, approve_plan=approve, show_plan=mock.DEFAULT,
                                 preflight_plan=mock.Mock(return_value={"passed": True, "verification_only": False,
                                                                        "requires_approval": True, "issues": []}),
                                 target_host=mock.Mock(return_value={"host": "192.0.2.10"}),
                                 known_host_fingerprints=mock.Mock(return_value=[]),
                                 ask=mock.Mock(side_effect=answers)), \
                mock.patch.object(main.run, "load_plan", return_value=(json.dumps(plan).encode(), plan, None)), \
                contextlib.redirect_stdout(io.StringIO()):
            ok = main.step_approve("plan-id", "inventory.json")
        return ok, approve

    def test_the_command_line_refuses_without_the_acceptance(self):
        plan = plan_of(self.dnf_entry())
        for answers in (["aapanel", "wrong", "APPROVE"], ["aapanel", "", "APPROVE"], ["aapanel", "aapanel", "APPROVE"]):
            with self.subTest(answers=answers):
                ok, approve = self.cli_approve(plan, answers)
                self.assertFalse(ok)
                approve.assert_not_called()
        ok, approve = self.cli_approve(plan, ["aapanel", ACK, "APPROVE"])
        self.assertTrue(ok)
        approve.assert_called_once()
        self.assertIn(b"SELinux from Enforcing to Permissive", approve.call_args.args[0], "bound to the plan bytes")

    # --- the web UI --------------------------------------------------------------

    def web_app(self, plan):
        app = webui_app.App.__new__(webui_app.App)
        app.bound_action = contextlib.contextmanager(lambda user, plan_id: (yield "action"))
        app.check = lambda plan_id, action=None: (json.dumps(plan).encode(), plan, None, [], {"verification_only": False})
        app.lock = threading.Lock()
        app.still_bound = lambda action: None
        app.config = types.SimpleNamespace(definitions_dir="definitions")
        app.audit = lambda *a, **k: None
        return app

    def test_the_web_ui_refuses_without_the_acceptance(self):
        plan = plan_of(self.dnf_entry())
        app = self.web_app(plan)
        record = {"approved_by": "vivek", "expires_at": "2026-11-28T11:00:00Z"}
        with mock.patch.object(webui_app, "approve_plan", return_value=record) as approve:
            for typed in ({"aapanel": "aapanel", "_confirm": "APPROVE"},
                          {"aapanel": "aapanel", ACK: "aapanel", "_confirm": "APPROVE"}):
                with self.subTest(typed=typed):
                    with self.assertRaisesRegex(ApprovalError, f"{ACK} not confirmed"):
                        app.approve("vivek", "plan-id", typed)
            approve.assert_not_called()
            app.approve("vivek", "plan-id", {"aapanel": "aapanel", ACK: ACK, "_confirm": "APPROVE"})
            approve.assert_called_once()

    def test_the_web_ui_form_shows_the_disclosure_and_asks_for_the_acceptance(self):
        html = webui_app.confirm_fields(plan_of(self.dnf_entry()))
        self.assertIn("Host changes: Observed on AlmaLinux 10.3", html)
        self.assertIn(f'name="name_{ACK}"', html)
        self.assertIn(f"Type <b>{ACK}</b> to accept these host changes by the vendor installer", html)


if __name__ == "__main__":
    unittest.main()
