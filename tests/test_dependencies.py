import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from devgit.core.git import set_workspace_root, get_workspace_root
from devgit.modules.dependencies import (
    parse_pubspec,
    constraint_allows,
    serve_git_deps,
    handle_git_deps_align,
)


def git(path, *args):
    return subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True)


APP_PUBSPEC = """name: shop_app
version: 2.1.0+40

environment:
  sdk: '>=3.0.0 <4.0.0'

dependencies:
  flutter:
    sdk: flutter
  http: ^1.1.0 # network
  intl: "0.18.1"
  core_kit: ^1.0.0
  fancy_lib:
    git:
      url: https://example.com/fancy.git
      path: packages/fancy
  local_lib:
    path: ../local_lib

dev_dependencies:
  flutter_test:
    sdk: flutter
  lints:
    hosted: https://pub.dev
    version: ^2.0.0
"""

CORE_PUBSPEC = """name: core_kit
version: 1.4.0+12

dependencies:
  http: ^1.2.0
  intl: 0.18.1
"""

MELOS_PKG_PUBSPEC = """name: ui_pkg
version: 0.3.0

dependencies:
  http: '>=1.0.0 <2.0.0'
  core_kit: ^1.4.0
"""


class TestPubspecParser(unittest.TestCase):
    def test_parses_kinds_and_constraints(self):
        parsed = parse_pubspec(APP_PUBSPEC)
        self.assertEqual(parsed["name"], "shop_app")
        self.assertEqual(parsed["version"], "2.1.0+40")
        deps = {(d["section"], d["name"]): d for d in parsed["deps"]}
        self.assertEqual(deps[("dependencies", "flutter")]["kind"], "sdk")
        self.assertEqual(deps[("dependencies", "flutter")]["sdk"], "flutter")
        self.assertEqual(deps[("dependencies", "http")]["constraint"], "^1.1.0")
        self.assertEqual(deps[("dependencies", "intl")]["constraint"], "0.18.1")
        self.assertEqual(deps[("dependencies", "fancy_lib")]["kind"], "git")
        self.assertEqual(deps[("dependencies", "local_lib")]["kind"], "path")
        self.assertEqual(deps[("dev_dependencies", "lints")]["kind"], "hosted")
        self.assertEqual(deps[("dev_dependencies", "lints")]["constraint"], "^2.0.0")
        self.assertNotIn(("environment", "sdk"), deps)

    def test_constraint_allows(self):
        self.assertTrue(constraint_allows("^1.2.0", "1.4.0"))
        self.assertFalse(constraint_allows("^1.2.0", "2.0.0"))
        self.assertFalse(constraint_allows("^0.3.0", "0.4.0"))
        self.assertTrue(constraint_allows("'>=1.0.0 <2.0.0'", "1.9.9"))
        self.assertFalse(constraint_allows(">=1.0.0 <2.0.0", "2.0.0"))
        self.assertTrue(constraint_allows("1.4.0", "1.4.0"))
        self.assertTrue(constraint_allows("any", "9.9.9"))
        self.assertIsNone(constraint_allows("^1.0.0", "not-a-version"))


class TestDependencyAlignment(unittest.TestCase):
    def setUp(self):
        self.addCleanup(set_workspace_root, get_workspace_root())
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()

        self.app = root / "shop_app"
        self.core = root / "core_kit"
        for repo in (self.app, self.core):
            repo.mkdir()
            git(repo, "init", "-b", "main")
        (self.app / "pubspec.yaml").write_text(APP_PUBSPEC)
        (self.core / "pubspec.yaml").write_text(CORE_PUBSPEC)
        melos_pkg = self.app / "packages" / "ui_pkg"
        melos_pkg.mkdir(parents=True)
        (melos_pkg / "pubspec.yaml").write_text(MELOS_PKG_PUBSPEC)
        # Build output must be ignored
        (self.app / "packages" / "ui_pkg" / "build").mkdir()
        (self.app / "packages" / "ui_pkg" / "build" / "pubspec.yaml").write_text("name: junk\n")

        set_workspace_root(root)

    def test_reports_mismatches_and_internal_packages(self):
        res = serve_git_deps("/api/git/deps")
        self.assertTrue(res["success"], res)
        self.assertEqual(res["pubspecCount"], 3)
        names = [p["name"] for p in res["packages"]]
        self.assertIn("http", names)
        self.assertNotIn("intl", names)  # "0.18.1" and 0.18.1 are the same constraint
        http = next(p for p in res["packages"] if p["name"] == "http")
        self.assertTrue(http["mismatched"])
        self.assertEqual(len(http["usages"]), 3)
        self.assertIn("packages/ui_pkg/pubspec.yaml", {u["pubspec"] for u in http["usages"]})
        self.assertEqual(http["suggestedConstraint"], "^1.2.0")

        core = next(p for p in res["packages"] if p["name"] == "core_kit")
        self.assertTrue(core["internal"])
        self.assertEqual(core["internalVersion"], "1.4.0+12")
        self.assertTrue(core["outdatedInternal"] is False)  # ^1.0.0 and ^1.4.0 both allow 1.4.0
        self.assertEqual(core["suggestedConstraint"], "^1.4.0")

        everything = serve_git_deps("/api/git/deps?onlyMismatched=false&package=intl")
        self.assertEqual([p["name"] for p in everything["packages"]], ["intl"])

    def test_outdated_internal_flagged(self):
        (self.core / "pubspec.yaml").write_text(CORE_PUBSPEC.replace("1.4.0+12", "2.0.0"))
        res = serve_git_deps("/api/git/deps")
        core = next(p for p in res["packages"] if p["name"] == "core_kit")
        self.assertTrue(core["outdatedInternal"])

    def test_align_dry_run_then_apply(self):
        original = (self.app / "pubspec.yaml").read_text()
        dry = handle_git_deps_align({"package": "http", "constraint": "^1.2.0", "dryRun": True})
        self.assertTrue(dry["success"], dry)
        self.assertEqual(len(dry["changed"]), 2)
        self.assertEqual(len(dry["unchanged"]), 1)
        self.assertEqual((self.app / "pubspec.yaml").read_text(), original)

        res = handle_git_deps_align({"package": "http", "constraint": "^1.2.0"})
        self.assertTrue(res["success"], res)
        app_text = (self.app / "pubspec.yaml").read_text()
        self.assertIn("  http: ^1.2.0 # network\n", app_text)
        ui_text = (self.app / "packages" / "ui_pkg" / "pubspec.yaml").read_text()
        self.assertIn("  http: ^1.2.0\n", ui_text)
        self.assertNotIn("http", [p["name"] for p in serve_git_deps("/api/git/deps")["packages"]])

    def test_align_hosted_map_and_range_quoting(self):
        res = handle_git_deps_align({
            "package": "lints",
            "constraint": ">=3.0.0 <4.0.0",
            "targets": [{"repo": str(self.app), "pubspec": "pubspec.yaml"}],
        })
        self.assertTrue(res["success"], res)
        self.assertIn("    version: '>=3.0.0 <4.0.0'\n", (self.app / "pubspec.yaml").read_text())

    def test_align_skips_git_and_path_deps(self):
        res = handle_git_deps_align({"package": "local_lib", "constraint": "^1.0.0"})
        self.assertTrue(res["success"], res)
        self.assertEqual(res["changed"], [])
        self.assertEqual(res["skipped"][0]["kind"], "path")

    def test_align_rejects_bad_input(self):
        self.assertFalse(handle_git_deps_align({"package": "http", "constraint": "^1.0.0\nevil: 1"})["success"])
        self.assertFalse(handle_git_deps_align({"package": "http", "constraint": "latest"})["success"])
        self.assertFalse(handle_git_deps_align({
            "package": "http", "constraint": "^1.0.0",
            "targets": [{"repo": str(self.app), "pubspec": "../core_kit/pubspec.yaml"}],
        })["success"])
        self.assertFalse(handle_git_deps_align({
            "package": "http", "constraint": "^1.0.0",
            "targets": [{"repo": "/tmp", "pubspec": "pubspec.yaml"}],
        })["success"])


if __name__ == "__main__":
    unittest.main()
