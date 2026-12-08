import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from devgit.core.git import get_workspace_root, set_workspace_root
from devgit.modules.identity_audit import handle_git_audit_fix, serve_git_audit_remotes


def git(path, *args):
    return subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True, text=True)


class TestIdentityAudit(unittest.TestCase):
    def setUp(self):
        self.addCleanup(set_workspace_root, get_workspace_root())
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()

        ws = root / "ws"
        self.r1 = ws / "repo1"
        self.r2 = ws / "repo2"
        for idx, (repo, name, email, url) in enumerate((
            (self.r1, "Alice", "alice@example.com", "https://github.com/acme/repo1.git"),
            (self.r2, "Bob", "bob@example.com", "git@github.com:acme/repo2.git"),
        ), start=1):
            bare = root / f"bare{idx}.git"
            git(root, "init", "--bare", "-b", "main", str(bare))
            repo.mkdir(parents=True)
            git(repo, "init", "-b", "main")
            git(repo, "config", "user.name", name)
            git(repo, "config", "user.email", email)
            (repo / "f.txt").write_text("hi\n", encoding="utf-8")
            git(repo, "add", ".")
            git(repo, "commit", "-m", "init")
            git(repo, "remote", "add", "origin", str(bare))
            git(repo, "push", "origin", "main")
            git(repo, "remote", "set-url", "origin", url)
        set_workspace_root(ws)

    def test_detects_mismatches_and_fixes_them(self):
        res = serve_git_audit_remotes("/api/git/audit/remotes?repoPath=all")
        self.assertTrue(res["success"], res)
        self.assertTrue(res["summary"]["identityMismatch"])
        self.assertTrue(res["summary"]["protocolMismatch"])

        fix_id = handle_git_audit_fix({
            "repoPath": "all",
            "action": "set_identity",
            "userName": "Alice",
            "userEmail": "alice@example.com",
        })
        self.assertTrue(fix_id["success"], fix_id)

        fix_proto = handle_git_audit_fix({"repoPath": "all", "action": "switch_protocol", "protocol": "https"})
        self.assertTrue(fix_proto["success"], fix_proto)

        fix_up = handle_git_audit_fix({"repoPath": "all", "action": "set_upstream"})
        self.assertTrue(fix_up["success"], fix_up)
        self.assertEqual(fix_up["updated"], 2)

        res2 = serve_git_audit_remotes("/api/git/audit/remotes?repoPath=all")
        self.assertFalse(res2["summary"]["identityMismatch"])
        self.assertFalse(res2["summary"]["protocolMismatch"])
        for row in res2["repos"]:
            self.assertEqual(row["upstream"], "origin/main")
            self.assertEqual(row["protocol"], "https")


if __name__ == "__main__":
    unittest.main()
