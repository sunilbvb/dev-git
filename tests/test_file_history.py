import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from devgit.core.git import set_workspace_root, get_workspace_root
from devgit.modules.file_history import (
    serve_git_tracked_files,
    serve_git_file_history,
    serve_git_blame,
)


def git(path, *args, author=None):
    cmd = ["git", "-C", str(path)]
    if author:
        cmd += ["-c", f"user.name={author}"]
    return subprocess.run(cmd + list(args), check=True, capture_output=True, text=True).stdout.strip()


class TestFileHistory(unittest.TestCase):
    def setUp(self):
        self.addCleanup(set_workspace_root, get_workspace_root())
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()
        self.repo = root / "history_repo"
        (self.repo / "lib").mkdir(parents=True)
        git(self.repo, "init", "-b", "main")
        git(self.repo, "config", "user.email", "test@example.com")
        git(self.repo, "config", "user.name", "Alice")
        git(self.repo, "config", "commit.gpgsign", "false")

        (self.repo / "lib" / "a.txt").write_text("line1\nline2\n")
        (self.repo / "README.md").write_text("readme\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", "add a")
        self.first = git(self.repo, "rev-parse", "HEAD")

        git(self.repo, "mv", "lib/a.txt", "lib/b.txt")
        git(self.repo, "commit", "-m", "rename a to b")

        (self.repo / "lib" / "b.txt").write_text("line1\nline2 changed\nline3\n")
        git(self.repo, "commit", "-am", "edit b", author="Bob")

        set_workspace_root(root)

    def q(self, endpoint, **params):
        qs = "&".join(f"{k}={v}" for k, v in {"repoPath": str(self.repo), **params}.items())
        return f"/api/git/{endpoint}?{qs}"

    def test_tracked_files_filter(self):
        res = serve_git_tracked_files(self.q("tracked-files", query="LIB"))
        self.assertTrue(res["success"], res)
        self.assertEqual(res["files"], ["lib/b.txt"])
        res = serve_git_tracked_files(self.q("tracked-files"))
        self.assertEqual(sorted(res["files"]), ["README.md", "lib/b.txt"])
        res = serve_git_tracked_files(self.q("tracked-files", limit="1"))
        self.assertTrue(res["truncated"])
        self.assertEqual(len(res["files"]), 1)

    def test_history_follows_rename(self):
        res = serve_git_file_history(self.q("file-history", file="lib/b.txt"))
        self.assertTrue(res["success"], res)
        subjects = [c["subject"] for c in res["commits"]]
        self.assertEqual(subjects, ["edit b", "rename a to b", "add a"])
        edit, rename, add = res["commits"]
        self.assertEqual(edit["author"], "Bob")
        self.assertEqual((edit["additions"], edit["deletions"]), (2, 1))
        self.assertEqual(rename["renamedFrom"], "lib/a.txt")
        self.assertEqual(rename["path"], "lib/b.txt")
        self.assertEqual(add["path"], "lib/a.txt")
        self.assertEqual(add["additions"], 2)

    def test_blame_head_and_old_rev(self):
        res = serve_git_blame(self.q("blame", file="lib/b.txt"))
        self.assertTrue(res["success"], res)
        self.assertEqual(res["totalLines"], 3)
        self.assertEqual([l["content"] for l in res["lines"]], ["line1", "line2 changed", "line3"])
        self.assertEqual([l["author"] for l in res["lines"]], ["Alice", "Bob", "Bob"])
        self.assertEqual(res["lines"][0]["hash"], self.first)
        self.assertIn(self.first, res["commits"])
        self.assertEqual(res["commits"][self.first]["summary"], "add a")

        old = serve_git_blame(self.q("blame", file="lib/a.txt", rev=self.first))
        self.assertTrue(old["success"], old)
        self.assertEqual([l["content"] for l in old["lines"]], ["line1", "line2"])

    def test_blame_missing_file_and_bad_paths(self):
        self.assertFalse(serve_git_blame(self.q("blame", file="nope.txt"))["success"])
        self.assertFalse(serve_git_blame(self.q("blame", file="../secret"))["success"])
        self.assertFalse(serve_git_blame(self.q("blame", file="/etc/passwd"))["success"])
        self.assertFalse(serve_git_blame(self.q("blame", file="lib/b.txt", rev="--output=x"))["success"])
        self.assertFalse(serve_git_file_history(self.q("file-history", file="lib/../../x"))["success"])

    def test_blame_truncates_large_files(self):
        import devgit.modules.file_history as fh
        original = fh.MAX_BLAME_LINES
        fh.MAX_BLAME_LINES = 2
        self.addCleanup(setattr, fh, "MAX_BLAME_LINES", original)
        res = serve_git_blame(self.q("blame", file="lib/b.txt"))
        self.assertTrue(res["success"], res)
        self.assertTrue(res["truncated"])
        self.assertEqual(len(res["lines"]), 2)

    def test_unknown_repo(self):
        res = serve_git_tracked_files("/api/git/tracked-files?repoPath=/does/not/exist")
        self.assertFalse(res["success"])


if __name__ == "__main__":
    unittest.main()
