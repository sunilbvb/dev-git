import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from devgit.core.git import set_workspace_root, get_workspace_root
from devgit.modules.policy import (
    check_branch_name,
    check_commit_allowed,
    serve_git_policy,
    handle_git_policy_save,
    handle_git_policy_check,
    load_policy,
)
from devgit.modules.branches import handle_git_branch_create, handle_git_hotfix_create
from devgit.modules.commits import handle_git_commit_async


def git(path, *args):
    return subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True, text=True)


class TestPolicy(unittest.TestCase):
    def setUp(self):
        self.addCleanup(set_workspace_root, get_workspace_root())
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name).resolve()

        env = mock.patch.dict(os.environ, {"DEVGIT_CONFIG_DIR": str(base / "config")})
        env.start()
        self.addCleanup(env.stop)

        self.workspace = base / "workspace"
        self.repo = self.workspace / "app_repo"
        self.repo.mkdir(parents=True)
        git(self.repo, "init", "-b", "main")
        git(self.repo, "config", "user.email", "test@example.com")
        git(self.repo, "config", "user.name", "Tester")
        (self.repo / "a.txt").write_text("a")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", "init")
        set_workspace_root(self.workspace)

    def test_defaults(self):
        policy = load_policy()
        self.assertEqual(policy["mode"], "warn")
        self.assertEqual(policy["protectedBranches"], ["main", "master"])
        for good in ("main", "develop", "feature/login", "features/v1.0.8/y", "hotfix/v1.0.1", "release/2.0.0"):
            self.assertTrue(check_branch_name(good)[0], good)
        for bad in ("Feature/Login", "my-branch", "feature/", "feature/Bad Name"):
            self.assertFalse(check_branch_name(bad)[0], bad)

    def test_save_validates(self):
        self.assertFalse(handle_git_policy_save({"mode": "loud"})["success"])
        self.assertFalse(handle_git_policy_save({"branchPattern": "("})["success"])
        self.assertFalse(handle_git_policy_save({"branchPattern": "a" * 301})["success"])
        self.assertFalse(handle_git_policy_save({"protectedBranches": ["--force"]})["success"])

        res = handle_git_policy_save({"mode": "block", "protectedBranches": "main, develop", "blockDirectCommits": True})
        self.assertTrue(res["success"], res)
        self.assertEqual(load_policy()["protectedBranches"], ["main", "develop"])
        self.assertEqual(load_policy()["mode"], "block")

    def test_check_endpoint_with_unsaved_pattern(self):
        self.assertTrue(handle_git_policy_check({"name": "feature/x"})["ok"])
        self.assertFalse(handle_git_policy_check({"name": "wip"})["ok"])
        self.assertTrue(handle_git_policy_check({"name": "wip", "branchPattern": "^wip$"})["ok"])
        self.assertFalse(handle_git_policy_check({"name": "--force"})["ok"])
        self.assertFalse(handle_git_policy_check({"name": "x", "branchPattern": "("})["success"])

    def test_off_mode_allows_everything(self):
        handle_git_policy_save({"mode": "off"})
        self.assertEqual(check_branch_name("whatever"), (True, ""))
        self.assertEqual(check_commit_allowed(self.repo, "main"), (True, ""))

    def test_warn_mode_creates_branch_with_warning(self):
        res = handle_git_branch_create({"repoPath": str(self.repo), "branchName": "wip", "checkout": False})
        self.assertTrue(res["success"], res)
        self.assertIn("policyWarning", res)

        res = handle_git_branch_create({"repoPath": str(self.repo), "branchName": "feature/ok", "checkout": False})
        self.assertTrue(res["success"], res)
        self.assertNotIn("policyWarning", res)

    def test_block_mode_blocks_bad_branch_and_hotfix(self):
        handle_git_policy_save({"mode": "block"})
        res = handle_git_branch_create({"repoPath": str(self.repo), "branchName": "wip", "checkout": False})
        self.assertFalse(res["success"])
        self.assertTrue(res.get("policy"))
        branches = git(self.repo, "branch", "--list", "wip").stdout
        self.assertEqual(branches.strip(), "")

        handle_git_policy_save({"branchPattern": "^(main|feature/.+)$"})
        res = handle_git_hotfix_create({"repoPath": str(self.repo), "name": "1.0.1"})
        self.assertFalse(res["success"])
        self.assertTrue(res.get("policy"))

    def test_commit_on_protected_branch(self):
        (self.repo / "b.txt").write_text("b")
        res = handle_git_commit_async({"repoPath": str(self.repo), "message": "warn only", "stageAll": True})
        self.assertTrue(res["success"], res)
        self.assertIn("protected branch 'main'", res["policyWarning"])

        handle_git_policy_save({"mode": "block"})
        (self.repo / "c.txt").write_text("c")
        res = handle_git_commit_async({"repoPath": str(self.repo), "message": "blocked", "stageAll": True})
        self.assertFalse(res["success"])
        self.assertTrue(res.get("policy"))
        log = git(self.repo, "log", "--format=%s").stdout
        self.assertNotIn("blocked", log)

        git(self.repo, "checkout", "-b", "feature/work")
        res = handle_git_commit_async({"repoPath": str(self.repo), "message": "on feature", "stageAll": True})
        self.assertTrue(res["success"], res)
        self.assertNotIn("policyWarning", res)

    def test_violations(self):
        remote = self.workspace.parent / "remote.git"
        subprocess.run(["git", "init", "--bare", "-b", "main", str(remote)], check=True, capture_output=True)
        git(self.repo, "remote", "add", "origin", str(remote))
        git(self.repo, "push", "-u", "origin", "main")
        git(self.repo, "branch", "Bad_Name")
        (self.repo / "d.txt").write_text("d")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", "direct")

        res = serve_git_policy("/api/git/policy")
        self.assertTrue(res["success"], res)
        kinds = {(v["type"], v["branch"]) for v in res["violations"]}
        self.assertIn(("branch_name", "Bad_Name"), kinds)
        self.assertIn(("direct_commits", "main"), kinds)
        direct = next(v for v in res["violations"] if v["type"] == "direct_commits")
        self.assertEqual(direct["ahead"], 1)
        self.assertIn("defaultBranchPattern", res["policy"])


if __name__ == "__main__":
    unittest.main()
