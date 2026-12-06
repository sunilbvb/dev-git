import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from devgit.core.git import set_workspace_root, get_workspace_root
from devgit.modules.changelog import (
    handle_git_changelog_preview,
    handle_git_changelog_write,
    parse_commit_message,
)


def git(path, *args):
    return subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True)


def commit(repo, name, message):
    (repo / name).write_text(message)
    git(repo, "add", ".")
    git(repo, "commit", "-m", message)


class TestParseCommitMessage(unittest.TestCase):
    def test_conventional_with_scope_and_bang(self):
        parsed = parse_commit_message("feat(api)!: drop v1 endpoints")
        self.assertEqual(parsed["type"], "feat")
        self.assertEqual(parsed["scope"], "api")
        self.assertEqual(parsed["description"], "drop v1 endpoints")
        self.assertTrue(parsed["breaking"])

    def test_breaking_change_footer(self):
        parsed = parse_commit_message("fix: rename option", "Body\n\nBREAKING CHANGE: option renamed")
        self.assertTrue(parsed["breaking"])

    def test_non_conventional(self):
        parsed = parse_commit_message("Update readme")
        self.assertEqual(parsed["type"], "")
        self.assertEqual(parsed["description"], "Update readme")


class TestChangelog(unittest.TestCase):
    def setUp(self):
        self.addCleanup(set_workspace_root, get_workspace_root())
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()
        self.repo = root / "changelog_repo"
        self.repo.mkdir(parents=True)
        git(self.repo, "init", "-b", "main")
        git(self.repo, "config", "user.email", "test@example.com")
        git(self.repo, "config", "user.name", "Tester")
        commit(self.repo, "a.txt", "feat: old feature")
        git(self.repo, "tag", "v1.0.0")
        commit(self.repo, "b.txt", "feat(ui): add dark mode")
        commit(self.repo, "c.txt", "fix: crash on start")
        commit(self.repo, "d.txt", "perf: faster scan")
        commit(self.repo, "e.txt", "refactor!: new config format")
        commit(self.repo, "f.txt", "docs: usage guide")
        commit(self.repo, "g.txt", "Bump deps")
        set_workspace_root(root)

    def test_preview_defaults_to_latest_tag(self):
        res = handle_git_changelog_preview({"repoPath": str(self.repo), "version": "1.1.0"})
        self.assertTrue(res["success"], res)
        self.assertEqual(res["fromRef"], "v1.0.0")
        self.assertEqual(res["commitCount"], 6)
        titles = [g["title"] for g in res["groups"]]
        # "refactor!" is breaking, so it lands in Breaking Changes rather than Refactoring.
        self.assertEqual(titles, ["Breaking Changes", "Features", "Bug Fixes", "Performance", "Documentation", "Other"])
        self.assertIn("## [1.1.0] - ", res["markdown"])
        self.assertIn("- **ui:** add dark mode", res["markdown"])
        self.assertNotIn("old feature", res["markdown"])

    def test_preview_without_tags_uses_all_history(self):
        git(self.repo, "tag", "-d", "v1.0.0")
        res = handle_git_changelog_preview({"repoPath": str(self.repo)})
        self.assertTrue(res["success"], res)
        self.assertEqual(res["fromRef"], "")
        self.assertEqual(res["commitCount"], 7)
        self.assertTrue(res["markdown"].startswith("## [Unreleased]"))

    def test_preview_rejects_bad_ref_and_repo(self):
        res = handle_git_changelog_preview({"repoPath": str(self.repo), "fromRef": "--output=x"})
        self.assertFalse(res["success"])
        res = handle_git_changelog_preview({"repoPath": "/nope"})
        self.assertFalse(res["success"])

    def test_write_creates_then_prepends_and_refuses_duplicate(self):
        res = handle_git_changelog_write({"repoPath": str(self.repo), "version": "1.1.0"})
        self.assertTrue(res["success"], res)
        text = (self.repo / "CHANGELOG.md").read_text()
        self.assertTrue(text.startswith("# Changelog\n\n## [1.1.0]"))

        commit(self.repo, "h.txt", "feat: newer thing")
        res = handle_git_changelog_write({"repoPath": str(self.repo), "fromRef": "HEAD~1", "version": "1.2.0"})
        self.assertTrue(res["success"], res)
        text = (self.repo / "CHANGELOG.md").read_text()
        self.assertLess(text.index("## [1.2.0]"), text.index("## [1.1.0]"))
        self.assertEqual(text.count("# Changelog"), 1)

        dup = handle_git_changelog_write({"repoPath": str(self.repo), "version": "1.2.0"})
        self.assertFalse(dup["success"])
        self.assertIn("already has", dup["error"])

        # Nothing was committed by the writer.
        status = subprocess.run(["git", "-C", str(self.repo), "status", "--porcelain"], capture_output=True, text=True).stdout
        self.assertIn("CHANGELOG.md", status)

    def test_write_keeps_intro_and_rejects_escape(self):
        (self.repo / "CHANGELOG.md").write_text("# Changelog\n\nAll notable changes.\n\n## [1.0.0] - 2020-01-01\n\n- first\n")
        res = handle_git_changelog_write({"repoPath": str(self.repo), "version": "1.1.0"})
        self.assertTrue(res["success"], res)
        text = (self.repo / "CHANGELOG.md").read_text()
        self.assertLess(text.index("All notable changes."), text.index("## [1.1.0]"))
        self.assertLess(text.index("## [1.1.0]"), text.index("## [1.0.0]"))

        for bad in ("../outside.md", "/tmp/x.md"):
            res = handle_git_changelog_write({"repoPath": str(self.repo), "version": "9.9.9", "file": bad})
            self.assertFalse(res["success"], bad)


if __name__ == "__main__":
    unittest.main()
