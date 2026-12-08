import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from devgit.core.git import get_workspace_root, set_workspace_root
from devgit.modules.secret_guard import serve_git_guard_scan


def git(path, *args):
    return subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True)


class TestSecretGuard(unittest.TestCase):
    def setUp(self):
        self.addCleanup(set_workspace_root, get_workspace_root())
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()
        self.remote = root / "remote.git"
        git(root, "init", "--bare", "-b", "main", str(self.remote))
        ws = root / "ws"
        self.repo = ws / "app"
        self.repo.mkdir(parents=True)
        git(self.repo, "init", "-b", "main")
        git(self.repo, "config", "user.name", "Tester")
        git(self.repo, "config", "user.email", "test@example.com")
        (self.repo / "ok.txt").write_text("clean\n", encoding="utf-8")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", "chore: init")
        git(self.repo, "remote", "add", "origin", str(self.remote))
        git(self.repo, "push", "-u", "origin", "main")
        set_workspace_root(ws)

    def test_clean_repo_passes(self):
        res = serve_git_guard_scan(f"/api/git/guard/scan?repoPath={self.repo}")
        self.assertTrue(res["success"], res)
        self.assertTrue(res["summary"]["clean"])

    def test_detects_secrets_and_redacts_in_staged_working_and_unpushed(self):
        fake_pat = "ghp_" + ("AbCd1234" * 4)
        fake_aws = "AKIA" + "1234567890ABCDEF"

        # Untracked .env
        (self.repo / ".env").write_text("DB_PASS=secret\n", encoding="utf-8")
        # Staged secret
        (self.repo / "cfg.py").write_text(f'TOKEN = "{fake_pat}"\n', encoding="utf-8")
        git(self.repo, "add", "cfg.py")

        res = serve_git_guard_scan(f"/api/git/guard/scan?repoPath={self.repo}")
        self.assertTrue(res["success"], res)
        self.assertFalse(res["summary"]["clean"])
        rules = {f["rule"] for f in res["findings"]}
        self.assertIn("sensitive_filename", rules)
        self.assertIn("github_pat", rules)
        for f in res["findings"]:
            self.assertNotIn(fake_pat, f["preview"])

        # Commit staged secret and check unpushed commit detection
        git(self.repo, "commit", "-m", "add cfg")
        (self.repo / "aws.txt").write_text(f"KEY={fake_aws}\n", encoding="utf-8")
        res2 = serve_git_guard_scan(f"/api/git/guard/scan?repoPath={self.repo}")
        scopes = {(f["scope"], f["rule"]) for f in res2["findings"]}
        self.assertIn(("unpushed", "github_pat"), scopes)
        self.assertIn(("working", "aws_access_key"), scopes)


if __name__ == "__main__":
    unittest.main()
