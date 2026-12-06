import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from devgit.core.git import set_workspace_root, get_workspace_root
from devgit.modules.rebase import (
    serve_git_rebase_plan,
    handle_git_rebase_apply,
    handle_git_rebase_squash,
)


def git(path, *args):
    return subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True, text=True).stdout.strip()


def subjects(repo, base="main"):
    out = git(repo, "log", "--reverse", "--format=%s", f"{base}..HEAD")
    return out.splitlines() if out else []


class TestRebase(unittest.TestCase):
    def setUp(self):
        self.addCleanup(set_workspace_root, get_workspace_root())
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()
        self.remote = root / "remote.git"
        subprocess.run(["git", "init", "--bare", "-b", "main", str(self.remote)], check=True, capture_output=True)

        self.repo = root / "rebase_repo"
        self.repo.mkdir()
        git(self.repo, "init", "-b", "main")
        git(self.repo, "config", "user.email", "test@example.com")
        git(self.repo, "config", "user.name", "Tester")
        git(self.repo, "config", "commit.gpgsign", "false")
        (self.repo / "base.txt").write_text("base\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", "init")
        git(self.repo, "remote", "add", "origin", str(self.remote))
        git(self.repo, "push", "-u", "origin", "main")

        git(self.repo, "checkout", "-b", "feature/work")
        for name in ("one", "two", "three"):
            (self.repo / f"{name}.txt").write_text(f"{name}\n")
            git(self.repo, "add", ".")
            git(self.repo, "commit", "-m", f"add {name}")

        set_workspace_root(root)

    def plan(self, base=""):
        q = f"/api/git/rebase/plan?repoPath={self.repo}"
        if base:
            q += f"&base={base}"
        return serve_git_rebase_plan(q)

    def test_plan_lists_branch_commits_oldest_first(self):
        res = self.plan()
        self.assertTrue(res["success"], res)
        self.assertEqual(res["base"], "main")
        self.assertEqual(res["branch"], "feature/work")
        self.assertEqual([c["subject"] for c in res["commits"]], ["add one", "add two", "add three"])
        self.assertFalse(res["pushed"])

    def test_plan_prefers_develop_as_default_base(self):
        git(self.repo, "branch", "develop", "main")
        res = self.plan()
        self.assertTrue(res["success"], res)
        self.assertEqual(res["base"], "develop")

    def test_plan_refuses_protected_branch(self):
        git(self.repo, "checkout", "main")
        res = self.plan()
        self.assertFalse(res["success"])
        self.assertIn("protected", res["error"])

    def test_plan_unknown_repo(self):
        res = serve_git_rebase_plan("/api/git/rebase/plan?repoPath=/nope")
        self.assertFalse(res["success"])

    def test_apply_reorder_reword_drop(self):
        commits = self.plan()["commits"]
        old_head = git(self.repo, "rev-parse", "HEAD")
        res = handle_git_rebase_apply({
            "repoPath": str(self.repo),
            "base": "main",
            "steps": [
                {"hash": commits[2]["hash"], "action": "reword", "message": "three first"},
                {"hash": commits[0]["hash"], "action": "pick"},
                {"hash": commits[1]["hash"], "action": "drop"},
            ],
        })
        self.assertTrue(res["success"], res)
        self.assertEqual(subjects(self.repo), ["three first", "add one"])
        self.assertFalse((self.repo / "two.txt").exists())
        self.assertFalse(res["needsForcePush"])
        # Backup branch keeps the old history
        self.assertEqual(git(self.repo, "rev-parse", res["backupBranch"]), old_head)
        self.assertTrue(res["backupBranch"].startswith("devgit-backup/feature/work-"))

    def test_apply_squash_with_message_and_fixup(self):
        commits = self.plan()["commits"]
        res = handle_git_rebase_apply({
            "repoPath": str(self.repo),
            "base": "main",
            "steps": [
                {"hash": commits[0]["hash"][:10], "action": "pick"},
                {"hash": commits[1]["hash"], "action": "squash", "message": "one and two"},
                {"hash": commits[2]["hash"], "action": "pick"},
            ],
        })
        self.assertTrue(res["success"], res)
        self.assertEqual(subjects(self.repo), ["one and two", "add three"])
        self.assertTrue((self.repo / "two.txt").exists())

        commits = self.plan()["commits"]
        res = handle_git_rebase_apply({
            "repoPath": str(self.repo),
            "base": "main",
            "steps": [
                {"hash": commits[0]["hash"], "action": "pick"},
                {"hash": commits[1]["hash"], "action": "fixup"},
            ],
        })
        self.assertTrue(res["success"], res)
        self.assertEqual(subjects(self.repo), ["one and two"])
        self.assertTrue((self.repo / "three.txt").exists())

    def test_apply_rejects_incomplete_or_foreign_steps(self):
        commits = self.plan()["commits"]
        res = handle_git_rebase_apply({
            "repoPath": str(self.repo), "base": "main",
            "steps": [{"hash": commits[0]["hash"], "action": "pick"}],
        })
        self.assertFalse(res["success"])
        self.assertIn("exactly once", res["error"])

        res = handle_git_rebase_apply({
            "repoPath": str(self.repo), "base": "main",
            "steps": [{"hash": "deadbeef", "action": "pick"}],
        })
        self.assertFalse(res["success"])

        res = handle_git_rebase_apply({
            "repoPath": str(self.repo), "base": "main",
            "steps": [
                {"hash": commits[0]["hash"], "action": "fixup"},
                {"hash": commits[1]["hash"], "action": "pick"},
                {"hash": commits[2]["hash"], "action": "pick"},
            ],
        })
        self.assertFalse(res["success"])
        self.assertIn("fold", res["error"])

    def test_apply_refuses_dirty_tree(self):
        (self.repo / "one.txt").write_text("changed\n")
        commits = self.plan()["commits"]
        res = handle_git_rebase_apply({
            "repoPath": str(self.repo), "base": "main",
            "steps": [{"hash": c["hash"], "action": "pick"} for c in commits],
        })
        self.assertFalse(res["success"])
        self.assertIn("uncommitted", res["error"])

    def test_conflict_aborts_and_keeps_branch(self):
        (self.repo / "one.txt").write_text("one\nedited\n")
        git(self.repo, "commit", "-am", "edit one")
        old_head = git(self.repo, "rev-parse", "HEAD")
        commits = self.plan()["commits"]
        # Dropping "add one" makes "edit one" conflict (modify/delete)
        steps = [{"hash": c["hash"], "action": "pick"} for c in commits]
        steps[0]["action"] = "drop"
        res = handle_git_rebase_apply({"repoPath": str(self.repo), "base": "main", "steps": steps})
        self.assertFalse(res["success"])
        self.assertIn("aborted", res["error"])
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), old_head)
        self.assertEqual(git(self.repo, "rev-parse", "--abbrev-ref", "HEAD"), "feature/work")
        self.assertFalse((self.repo / ".git" / "rebase-merge").exists())

    def test_squash_all(self):
        tree_before = git(self.repo, "rev-parse", "HEAD^{tree}")
        res = handle_git_rebase_squash({"repoPath": str(self.repo), "base": "main", "message": "feature: all work"})
        self.assertTrue(res["success"], res)
        self.assertEqual(subjects(self.repo), ["feature: all work"])
        self.assertEqual(git(self.repo, "rev-parse", "HEAD^{tree}"), tree_before)
        self.assertFalse(res["needsForcePush"])

    def test_squash_requires_message(self):
        res = handle_git_rebase_squash({"repoPath": str(self.repo), "base": "main", "message": ""})
        self.assertFalse(res["success"])

    def test_pushed_branch_flags_force_push(self):
        git(self.repo, "push", "-u", "origin", "feature/work")
        plan = self.plan()
        self.assertTrue(plan["pushed"])
        self.assertEqual(plan["upstream"], "origin/feature/work")
        res = handle_git_rebase_squash({"repoPath": str(self.repo), "base": "main", "message": "squashed"})
        self.assertTrue(res["success"], res)
        self.assertTrue(res["needsForcePush"])


if __name__ == "__main__":
    unittest.main()
