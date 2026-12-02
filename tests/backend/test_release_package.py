"""Release packaging (owner decision 2026-12-01): no draft variant ships.

bridge.components.release_definitions strips the drafts and validates what
is left; docs/webui/package-release.sh names the archive after VERSION and
the revision and also runs the Bash validator. The script is run here on a
throw-away repository that holds a copy of the current tree.
"""

import json
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

from bridge.components import release_definitions
from bridge.components.contracts import DefinitionError

ROOT = Path(__file__).resolve().parents[2]
DEFS = ROOT / "definitions/components"
SCRIPT = ROOT / "docs/webui/package-release.sh"


def copy_definitions(target):
    shutil.copytree(DEFS, target)
    return target


def draft_everything(defs, component):
    """A fixture: every variant of one component marked draft."""
    path = defs / f"{component}.json"
    data = json.loads(path.read_text())
    for variant in data["variants"]:
        variant["support"] = "draft"
    path.write_text(json.dumps(data))


class StripDraftsTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.defs = copy_definitions(Path(self.tmp.name) / "components")

    def variants(self):
        return {(json.loads(p.read_text())["id"], v["variant_id"]): v["support"]
                for p in self.defs.glob("*.json") for v in json.loads(p.read_text())["variants"]}

    def test_current_tree_releases_only_supported_variants(self):
        before = self.variants()
        report = release_definitions.strip_drafts(self.defs)
        after = self.variants()
        self.assertEqual(set(after.values()), {"supported"})
        self.assertEqual(set(after), {k for k, s in before.items() if s == "supported"})
        self.assertEqual({tuple(v) for v in report["removed_variants"]},
                         {k for k, s in before.items() if s == "draft"})
        self.assertEqual({tuple(v) for v in report["removed_variants"]}, {
            ("aapanel", "apt-vendor-installer"), ("aapanel", "dnf-vendor-installer"),
            ("cyberpanel", "dnf-vendor-installer"), ("mongodb", "debian12-vendor")})
        self.assertEqual(report["removed_components"], [], "every component has a released variant")
        for variant in ("ubuntu2404-vendor-installer", "almalinux103-vendor-installer"):
            self.assertIn(("aapanel", variant), after, "the exact-build variants ship")
        self.assertIn(("cyberpanel", "apt-vendor-installer"), after)

    def test_a_component_without_released_variants_is_removed(self):
        draft_everything(self.defs, "cyberpanel")
        report = release_definitions.strip_drafts(self.defs)
        self.assertEqual(report["removed_components"], ["cyberpanel"])
        self.assertFalse((self.defs / "cyberpanel.json").exists())

    def test_unchanged_definitions_keep_their_bytes(self):
        before = (self.defs / "nginx.json").read_bytes()
        release_definitions.strip_drafts(self.defs)
        self.assertEqual((self.defs / "nginx.json").read_bytes(), before)

    def test_a_required_dependency_without_released_variants_is_refused(self):
        php = json.loads((self.defs / "php.json").read_text())
        for variant in php["variants"]:
            variant["support"] = "draft"
        (self.defs / "php.json").write_text(json.dumps(php))
        with self.assertRaisesRegex(DefinitionError, "requires php"):
            release_definitions.strip_drafts(self.defs)

    def test_an_invalid_definition_is_refused(self):
        nginx = json.loads((self.defs / "nginx.json").read_text())
        nginx["variants"][0]["steps"][0]["type"] = "run_anything"
        (self.defs / "nginx.json").write_text(json.dumps(nginx))
        with self.assertRaises(DefinitionError):
            release_definitions.strip_drafts(self.defs)

    def test_command_line_reports_what_it_removed(self):
        draft_everything(self.defs, "cyberpanel")
        result = subprocess.run(["python3", "-m", "bridge.components.release_definitions", str(self.defs)],
                                cwd=ROOT, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Removed draft variant: mongodb debian12-vendor", result.stdout)
        self.assertIn("Removed component without released variants: cyberpanel", result.stdout)


class PackageScriptTests(unittest.TestCase):
    """The real script on a throw-away repository with a copy of the tree."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.repo, self.out = base / "repo", base / "out"
        self.out.mkdir()
        for part in ("bridge", "backend", "definitions"):
            shutil.copytree(ROOT / part, self.repo / part,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        (self.repo / "docs/webui").mkdir(parents=True)
        shutil.copy(SCRIPT, self.repo / "docs/webui/package-release.sh")
        shutil.copy(ROOT / "VERSION", self.repo / "VERSION")
        self.git("init", "-q")
        self.commit()

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True, text=True,
                              timeout=60).stdout.strip()

    def commit(self):
        self.git("add", "-A")
        self.git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "x")
        return self.git("rev-parse", "HEAD")

    def package(self, revision="HEAD"):
        return subprocess.run(["bash", str(self.repo / "docs/webui/package-release.sh"), revision, str(self.out)],
                              capture_output=True, text=True, timeout=300)

    def test_archive_is_named_by_version_and_ships_no_draft(self):
        revision = self.git("rev-parse", "HEAD")
        version = (ROOT / "VERSION").read_text().strip()
        result = self.package()
        self.assertEqual(result.returncode, 0, result.stderr)
        name = f"dssa-webui-{version}-{revision[:12]}"
        archive = self.out / f"{name}.tar.gz"
        self.assertTrue(archive.exists())
        self.assertIn(f"Version {version}", result.stdout)
        with tarfile.open(archive) as tar:
            names = tar.getnames()
            cyberpanel = json.load(tar.extractfile(f"{name}/definitions/components/cyberpanel.json"))
            self.assertEqual([v["variant_id"] for v in cyberpanel["variants"]], ["apt-vendor-installer", "almalinux103-vendor-installer"])
            supports = set()
            for member in names:
                if member.startswith(f"{name}/definitions/components/") and member.endswith(".json"):
                    data = json.load(tar.extractfile(member))
                    supports |= {v["support"] for v in data["variants"]}
        self.assertEqual(supports, {"supported"})
        self.assertEqual([p.name for p in self.out.iterdir()], [archive.name], "no staging file left")

    def test_an_existing_archive_is_not_overwritten(self):
        self.assertEqual(self.package().returncode, 0)
        result = self.package()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("already exists", result.stderr)

    def test_a_revision_without_a_valid_version_is_refused(self):
        (self.repo / "VERSION").write_text("next\n")
        self.commit()
        result = self.package()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no valid VERSION", result.stderr)
        self.assertEqual(list(self.out.iterdir()), [])

    def test_a_definition_failing_validation_stops_the_release(self):
        path = self.repo / "definitions/components/nginx.json"
        data = json.loads(path.read_text())
        data["variants"][0]["steps"][0]["type"] = "run_anything"
        path.write_text(json.dumps(data))
        self.commit()
        result = self.package()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(list(self.out.iterdir()), [], "nothing written")


if __name__ == "__main__":
    unittest.main()
