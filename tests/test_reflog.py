import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from devgit.core.git import set_workspace_root, get_workspace_root
from devgit.modules.reflog import serve_git_reflog, handle_git_reflog_restore


def git(path, *args):
    return subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True, text=True).stdout.strip()


class TestGitReflog(unittest.TestCase):
    def setUp(self):
        self.addCleanup(set_workspace_root, get_workspace_root())
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()
        self.repo = root / "reflog_repo"
        self.repo.mkdir(parents=True)
        git(self.repo, "init", "-b", "main")
        git(self.repo, "config", "user.email", "test@example.com")
        git(self.repo, "config", "user.name", "Tester")
        for i in range(3):
            (self.repo / "f.txt").write_text(f"v{i}")
            git(self.repo, "add", ".")
            git(self.repo, "commit", "-m", f"commit {i}")
        set_workspace_root(root)

    def reflog(self, extra=""):
        return serve_git_reflog(f"/api/git/reflog?repoPath={self.repo}{extra}")

    def test_lists_entries(self):
        res = self.reflog()
        self.assertTrue(res["success"], res)
        self.assertEqual(res["currentBranch"], "main")
        self.assertGreaterEqual(len(res["entries"]), 3)
        first = res["entries"][0]
        self.assertEqual(first["selector"], "HEAD@{0}")
        self.assertEqual(first["action"], "commit")
        self.assertEqual(first["message"], "commit 2")
        self.assertEqual(first["hash"], git(self.repo, "rev-parse", "HEAD"))
        self.assertGreater(first["timestamp"], 0)

    def test_limit_and_branch_ref(self):
        res = self.reflog("&limit=1&ref=main")
        self.assertTrue(res["success"], res)
        self.assertEqual(len(res["entries"]), 1)
        self.assertEqual(res["entries"][0]["selector"], "main@{0}")

    def test_rejects_bad_input(self):
        self.assertFalse(self.reflog("&ref=--all")["success"])
        self.assertFalse(serve_git_reflog("/api/git/reflog?repoPath=/nope")["success"])
        res = handle_git_reflog_restore({"repoPath": str(self.repo), "hash": "--hard", "mode": "reset"})
        self.assertFalse(res["success"])

    def test_undo_hard_reset_with_backup(self):
        lost = git(self.repo, "rev-parse", "HEAD")
        git(self.repo, "reset", "--hard", "HEAD~2")
        res = self.reflog()
        entry = next(e for e in res["entries"] if e["hash"] == lost)

        out = handle_git_reflog_restore({"repoPath": str(self.repo), "hash": entry["selector"], "mode": "reset"})
        self.assertTrue(out["success"], out)
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), lost)
        backup = out["backupBranch"]
        self.assertTrue(backup.startswith("devgit-backup/main-"))
        self.assertEqual(git(self.repo, "rev-parse", backup), git(self.repo, "rev-parse", "HEAD~2"))

    def test_reset_keeps_local_changes_safe(self):
        target = git(self.repo, "rev-parse", "HEAD~1")
        (self.repo / "f.txt").write_text("uncommitted")
        out = handle_git_reflog_restore({"repoPath": str(self.repo), "hash": target, "mode": "reset"})
        self.assertFalse(out["success"], out)
        self.assertEqual((self.repo / "f.txt").read_text(), "uncommitted")
        self.assertNotIn("devgit-backup", git(self.repo, "branch"))

    def test_reset_refuses_detached_head(self):
        git(self.repo, "checkout", "--detach", "HEAD~1")
        out = handle_git_reflog_restore({"repoPath": str(self.repo), "hash": "HEAD@{1}", "mode": "reset"})
        self.assertFalse(out["success"])
        self.assertIn("detached", out["error"])

    def test_restore_as_branch(self):
        old = git(self.repo, "rev-parse", "HEAD~1")
        out = handle_git_reflog_restore({"repoPath": str(self.repo), "hash": old[:8], "mode": "branch", "name": "restore/old"})
        self.assertTrue(out["success"], out)
        self.assertEqual(git(self.repo, "rev-parse", "restore/old"), old)
        again = handle_git_reflog_restore({"repoPath": str(self.repo), "hash": old, "mode": "branch", "name": "restore/old"})
        self.assertFalse(again["success"])
        bad = handle_git_reflog_restore({"repoPath": str(self.repo), "hash": old, "mode": "branch", "name": "-x"})
        self.assertFalse(bad["success"])

    def test_deleted_branch_detected_and_recovered(self):
        git(self.repo, "checkout", "-b", "feature/gone")
        (self.repo / "g.txt").write_text("gone")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", "gone work")
        tip = git(self.repo, "rev-parse", "HEAD")
        git(self.repo, "checkout", "main")
        git(self.repo, "branch", "-D", "feature/gone")

        res = self.reflog()
        deleted = {b["name"]: b for b in res["deletedBranches"]}
        self.assertIn("feature/gone", deleted)
        self.assertEqual(deleted["feature/gone"]["hash"], tip)
        self.assertNotIn("main", deleted)

        out = handle_git_reflog_restore({"repoPath": str(self.repo), "hash": tip, "mode": "branch", "name": "feature/gone"})
        self.assertTrue(out["success"], out)
        self.assertNotIn("feature/gone", {b["name"] for b in self.reflog()["deletedBranches"]})


if __name__ == "__main__":
    unittest.main()
