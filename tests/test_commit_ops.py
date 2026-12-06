import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from devgit.core.git import set_workspace_root, get_workspace_root
from devgit.modules.commit_ops import handle_git_cherry_pick, handle_git_revert
from devgit.modules.conflicts import handle_git_conflict_abort


def git(path, *args):
    return subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True, text=True).stdout.strip()


class TestCommitOps(unittest.TestCase):
    def setUp(self):
        self.addCleanup(set_workspace_root, get_workspace_root())
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()
        self.repo = root / "ops_repo"
        self.repo.mkdir(parents=True)
        git(self.repo, "init", "-b", "main")
        git(self.repo, "config", "user.email", "test@example.com")
        git(self.repo, "config", "user.name", "Tester")
        (self.repo / "base.txt").write_text("base\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", "init")
        set_workspace_root(root)

    def commit_file(self, name, content, msg):
        (self.repo / name).write_text(content)
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", msg)
        return git(self.repo, "rev-parse", "HEAD")

    def test_cherry_pick_onto_target_branch(self):
        git(self.repo, "branch", "release")
        git(self.repo, "checkout", "-b", "feature/x")
        c1 = self.commit_file("a.txt", "a\n", "add a")
        c2 = self.commit_file("b.txt", "b\n", "add b")

        res = handle_git_cherry_pick({"repoPath": str(self.repo), "hashes": [c1, c2[:9]], "targetBranch": "release"})
        self.assertTrue(res["success"], res)
        self.assertEqual(res["branch"], "release")
        self.assertEqual(len(res["picked"]), 2)
        self.assertEqual(git(self.repo, "rev-parse", "--abbrev-ref", "HEAD"), "release")
        self.assertTrue((self.repo / "b.txt").exists())
        self.assertIn(f"cherry picked from commit {c2}", git(self.repo, "log", "-1", "--format=%B"))

    def test_cherry_pick_requires_clean_tree_to_switch(self):
        git(self.repo, "branch", "release")
        c1 = self.commit_file("a.txt", "a\n", "add a")
        (self.repo / "base.txt").write_text("dirty\n")
        res = handle_git_cherry_pick({"repoPath": str(self.repo), "hash": c1, "targetBranch": "release"})
        self.assertFalse(res["success"])
        self.assertEqual(git(self.repo, "rev-parse", "--abbrev-ref", "HEAD"), "main")

    def test_cherry_pick_conflict_reports_and_abort(self):
        git(self.repo, "checkout", "-b", "feature/x")
        c1 = self.commit_file("base.txt", "feature\n", "feature change")
        git(self.repo, "checkout", "main")
        self.commit_file("base.txt", "main\n", "main change")

        res = handle_git_cherry_pick({"repoPath": str(self.repo), "hash": c1})
        self.assertFalse(res["success"])
        self.assertTrue(res["conflict"])
        self.assertTrue(res["inProgress"])
        self.assertIn("base.txt", res["conflicts"])
        self.assertIn("Conflict Resolver", res["error"])

        abort = handle_git_conflict_abort({"repoPath": str(self.repo)})
        self.assertTrue(abort["success"], abort)
        self.assertEqual((self.repo / "base.txt").read_text(), "main\n")

    def test_rejects_bad_input(self):
        self.assertFalse(handle_git_cherry_pick({"repoPath": str(self.repo), "hash": "--abort"})["success"])
        self.assertFalse(handle_git_cherry_pick({"repoPath": str(self.repo), "hash": "deadbeef"})["success"])
        self.assertFalse(handle_git_cherry_pick({"repoPath": "/nope", "hash": "abcd"})["success"])
        c1 = git(self.repo, "rev-parse", "HEAD")
        self.assertFalse(handle_git_cherry_pick({"repoPath": str(self.repo), "hash": c1, "targetBranch": "-f"})["success"])
        self.assertFalse(handle_git_cherry_pick({"repoPath": str(self.repo), "hash": c1, "targetBranch": "missing"})["success"])
        self.assertFalse(handle_git_revert({"repoPath": str(self.repo), "hash": "HEAD;rm"})["success"])

    def test_revert_commit(self):
        c1 = self.commit_file("a.txt", "a\n", "add a")
        res = handle_git_revert({"repoPath": str(self.repo), "hash": c1})
        self.assertTrue(res["success"], res)
        self.assertFalse((self.repo / "a.txt").exists())
        self.assertIn("Revert", git(self.repo, "log", "-1", "--format=%s"))

    def test_revert_merge_commit_uses_first_parent(self):
        git(self.repo, "checkout", "-b", "feature/m")
        self.commit_file("m.txt", "m\n", "add m")
        git(self.repo, "checkout", "main")
        self.commit_file("other.txt", "o\n", "other")
        git(self.repo, "merge", "--no-ff", "-m", "merge m", "feature/m")
        merge = git(self.repo, "rev-parse", "HEAD")

        res = handle_git_revert({"repoPath": str(self.repo), "hash": merge})
        self.assertTrue(res["success"], res)
        self.assertIn("merge", res["message"])
        self.assertFalse((self.repo / "m.txt").exists())
        self.assertTrue((self.repo / "other.txt").exists())

    def test_revert_conflict_and_abort(self):
        c1 = self.commit_file("base.txt", "one\n", "one")
        self.commit_file("base.txt", "two\n", "two")
        res = handle_git_revert({"repoPath": str(self.repo), "hash": c1})
        self.assertFalse(res["success"])
        self.assertTrue(res["conflict"])
        abort = handle_git_conflict_abort({"repoPath": str(self.repo)})
        self.assertTrue(abort["success"], abort)
        self.assertEqual((self.repo / "base.txt").read_text(), "two\n")


if __name__ == "__main__":
    unittest.main()
