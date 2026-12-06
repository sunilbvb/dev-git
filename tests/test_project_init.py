import io
import json
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from devgit import mcp_tools
from devgit.core.git import get_workspace_root, set_workspace_root
from devgit.modules.project_init import handle_git_project_create, serve_git_project_preview


def git(path, *args):
    return subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True, text=True)


class FakeResponse:
    def __init__(self, status, payload, headers=None):
        self.status = status
        self._raw = json.dumps(payload).encode("utf-8")
        self.headers = headers or {}

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def http_error(url, code, payload, headers=None):
    return urllib.error.HTTPError(
        url,
        code,
        "err",
        headers or {},
        io.BytesIO(json.dumps(payload).encode("utf-8")),
    )


class TestProjectInit(unittest.TestCase):
    def setUp(self):
        self.addCleanup(set_workspace_root, get_workspace_root())
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.ws = self.root / "workspace"
        self.ws.mkdir(parents=True)
        set_workspace_root(self.ws)

    def test_preview_existing_new_and_outside_paths(self):
        existing = self.ws / "existing_app"
        existing.mkdir()
        (existing / "main.py").write_text("print('hi')\n", encoding="utf-8")
        (existing / ".env").write_text("SECRET=1\n", encoding="utf-8")
        (existing / "key.pem").write_text("KEY\n", encoding="utf-8")

        res = serve_git_project_preview(f"/api/git/project/preview?path={existing}")
        self.assertTrue(res["success"], res)
        self.assertTrue(res["exists"])
        self.assertFalse(res["isGitRepo"])
        self.assertTrue(res["hasFiles"])
        self.assertEqual(res["suggestedName"], "existing_app")
        self.assertEqual(res["sensitiveFiles"], [".env", "key.pem"])

        missing = self.ws / "brand_new"
        res2 = serve_git_project_preview(f"/api/git/project/preview?path={missing}")
        self.assertTrue(res2["success"], res2)
        self.assertFalse(res2["exists"])
        self.assertFalse(res2["isGitRepo"])

        outside = self.root / "outside"
        res3 = serve_git_project_preview(f"/api/git/project/preview?path={outside}")
        self.assertFalse(res3["success"])
        self.assertIn("workspace", res3["error"])

    def test_create_requires_token_without_touching_disk(self):
        target = self.ws / "no_token_proj"
        res = handle_git_project_create({"path": str(target), "name": "no-token-proj"})
        self.assertFalse(res["success"])
        self.assertEqual(res.get("code"), "missing_token")
        self.assertFalse(target.exists())

    def test_create_fails_on_invalid_token_401(self):
        target = self.ws / "bad_auth"
        with mock.patch(
            "urllib.request.urlopen",
            side_effect=http_error("https://api.github.com/user", 401, {"message": "Bad credentials"}),
        ):
            res = handle_git_project_create({"path": str(target), "name": "bad-auth", "githubToken": "bad"})
        self.assertFalse(res["success"])
        self.assertEqual(res["httpStatus"], 401)
        self.assertIn("Bad credentials", res["error"])
        self.assertFalse(target.exists())

    def test_classic_pat_scope_enforcement(self):
        target = self.ws / "scope_check"

        def no_repo_scope(req, timeout=None):
            return FakeResponse(200, {"login": "alice"}, {"X-OAuth-Scopes": "read:user"})

        with mock.patch("urllib.request.urlopen", side_effect=no_repo_scope):
            res = handle_git_project_create(
                {"path": str(target), "name": "scope-check", "private": True, "githubToken": "tok"}
            )
        self.assertFalse(res["success"])
        self.assertEqual(res["code"], "insufficient_scope")
        self.assertIn("repo", res["error"])
        self.assertIn("read:user", res["error"])
        self.assertFalse(target.exists())

        def public_only_scope(req, timeout=None):
            return FakeResponse(200, {"login": "alice"}, {"X-OAuth-Scopes": "public_repo"})

        with mock.patch("urllib.request.urlopen", side_effect=public_only_scope):
            res_priv = handle_git_project_create(
                {"path": str(target), "name": "scope-check", "private": True, "githubToken": "tok"}
            )
        self.assertFalse(res_priv["success"])
        self.assertEqual(res_priv["code"], "insufficient_scope")

    def test_fine_grained_pat_403_from_post_repos(self):
        target = self.ws / "fg_denied"

        def fake_urlopen(req, timeout=None):
            if req.full_url.endswith("/user"):
                return FakeResponse(200, {"login": "alice"})  # No X-OAuth-Scopes header
            raise http_error(
                req.full_url,
                403,
                {"message": "Resource not accessible by personal access token"},
            )

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            res = handle_git_project_create({"path": str(target), "name": "fg-denied", "githubToken": "fg_tok"})
        self.assertFalse(res["success"])
        self.assertEqual(res["httpStatus"], 403)
        self.assertIn("Resource not accessible by personal access token", res["error"])
        self.assertIn("Administration: Read and write", res["error"])
        self.assertFalse(target.exists())

    def test_duplicate_repo_422_reports_exact_github_error(self):
        target = self.ws / "dup_repo"

        def fake_urlopen(req, timeout=None):
            if req.full_url.endswith("/user"):
                return FakeResponse(200, {"login": "alice"}, {"X-OAuth-Scopes": "repo"})
            raise http_error(
                req.full_url,
                422,
                {
                    "message": "Repository creation failed.",
                    "errors": [{"message": "name already exists on this account"}],
                },
            )

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            res = handle_git_project_create({"path": str(target), "name": "dup-repo", "githubToken": "tok"})
        self.assertFalse(res["success"])
        self.assertEqual(res["httpStatus"], 422)
        self.assertIn("name already exists on this account", res["error"])
        self.assertFalse(target.exists())

    def test_create_brand_new_project_with_optional_data_and_push(self):
        bare_remote = self.root / "remote-brand-new.git"
        git(self.root, "init", "--bare", "-b", "main", str(bare_remote))
        target = self.ws / "brand_new"
        requests_seen = []

        def fake_urlopen(req, timeout=None):
            body = json.loads(req.data.decode("utf-8")) if req.data else None
            requests_seen.append((req.get_method(), req.full_url, body))
            if req.full_url == "https://api.github.com/user":
                return FakeResponse(200, {"login": "alice", "name": "Alice"}, {"X-OAuth-Scopes": "public_repo"})
            if req.full_url == "https://api.github.com/gitignore/templates/Python":
                return FakeResponse(200, {"name": "Python", "source": "__pycache__/\n*.pyc\n"})
            if req.full_url == "https://api.github.com/licenses/mit":
                return FakeResponse(200, {"key": "mit", "body": "MIT License\n"})
            if req.full_url == "https://api.github.com/user/repos":
                return FakeResponse(
                    201,
                    {
                        "name": "brand-new",
                        "full_name": "alice/brand-new",
                        "private": False,
                        "html_url": "https://github.com/alice/brand-new",
                        "clone_url": str(bare_remote),
                    },
                )
            if req.full_url == "https://api.github.com/repos/alice/brand-new/topics":
                return FakeResponse(200, {"names": ["git", "automation"]})
            raise AssertionError(f"Unexpected URL: {req.full_url}")

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            res = handle_git_project_create(
                {
                    "path": str(target),
                    "name": "brand-new",
                    "private": False,
                    "description": "Demo project",
                    "homepage": "https://example.com",
                    "topics": "Git, automation",
                    "defaultBranch": "main",
                    "createReadme": True,
                    "gitignoreTemplate": "Python",
                    "licenseTemplate": "mit",
                    "commitMessage": "feat: initial project",
                    "gitUserName": "Alice",
                    "gitUserEmail": "alice@example.com",
                    "push": True,
                    "githubToken": "tok123",
                }
            )

        self.assertTrue(res["success"], res)
        self.assertTrue(res["repoCreated"])
        self.assertTrue(res["pushed"])
        self.assertTrue(res["topicsApplied"])
        self.assertEqual(res["url"], "https://github.com/alice/brand-new")
        self.assertTrue((target / ".git").is_dir())
        self.assertIn("Demo project", (target / "README.md").read_text(encoding="utf-8"))
        self.assertIn("__pycache__/", (target / ".gitignore").read_text(encoding="utf-8"))
        self.assertIn("MIT License", (target / "LICENSE").read_text(encoding="utf-8"))

        # Verify commit was actually pushed to the bare remote
        remote_log = git(bare_remote, "log", "-1", "--format=%s", "main").stdout.strip()
        self.assertEqual(remote_log, "feat: initial project")

        post_call = [r for r in requests_seen if r[0] == "POST"][0]
        self.assertEqual(post_call[1], "https://api.github.com/user/repos")
        self.assertFalse(post_call[2]["auto_init"])
        self.assertEqual(post_call[2]["description"], "Demo project")
        self.assertEqual(post_call[2]["homepage"], "https://example.com")

    def test_existing_folder_preserves_existing_files_and_pushes(self):
        bare_remote = self.root / "remote-existing.git"
        git(self.root, "init", "--bare", "-b", "main", str(bare_remote))
        target = self.ws / "existing_code"
        target.mkdir()
        (target / "app.py").write_text("print('hello')\n", encoding="utf-8")
        (target / "README.md").write_text("Keep me\n", encoding="utf-8")

        def fake_urlopen(req, timeout=None):
            if req.full_url.endswith("/user"):
                return FakeResponse(200, {"login": "alice"}, {"X-OAuth-Scopes": "repo"})
            if req.full_url.endswith("/orgs/my-org"):
                return FakeResponse(200, {"login": "my-org"})
            if req.full_url.endswith("/orgs/my-org/repos"):
                return FakeResponse(
                    201,
                    {
                        "name": "existing-code",
                        "full_name": "my-org/existing-code",
                        "private": True,
                        "html_url": "https://github.com/my-org/existing-code",
                        "clone_url": str(bare_remote),
                    },
                )
            raise AssertionError(f"Unexpected URL: {req.full_url}")

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            res = handle_git_project_create(
                {
                    "path": str(target),
                    "name": "existing-code",
                    "owner": "my-org",
                    "private": True,
                    "createReadme": True,
                    "createGitignore": True,
                    "githubToken": "tok123",
                }
            )

        self.assertTrue(res["success"], res)
        self.assertEqual((target / "README.md").read_text(encoding="utf-8"), "Keep me\n")
        self.assertTrue((target / ".gitignore").is_file())
        ls_tree = git(bare_remote, "ls-tree", "--name-only", "main").stdout.splitlines()
        self.assertIn("app.py", ls_tree)
        self.assertIn("README.md", ls_tree)
        self.assertIn(".gitignore", ls_tree)

    def test_push_failure_returns_created_repo_url(self):
        target = self.ws / "push_fail"

        def fake_urlopen(req, timeout=None):
            if req.full_url.endswith("/user"):
                return FakeResponse(200, {"login": "alice"})
            if req.full_url.endswith("/user/repos"):
                return FakeResponse(
                    201,
                    {
                        "name": "push-fail",
                        "full_name": "alice/push-fail",
                        "private": True,
                        "html_url": "https://github.com/alice/push-fail",
                        "clone_url": str(self.root / "missing-remote.git"),
                    },
                )
            raise AssertionError(f"Unexpected URL: {req.full_url}")

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            res = handle_git_project_create(
                {
                    "path": str(target),
                    "name": "push-fail",
                    "createReadme": True,
                    "githubToken": "tok123",
                }
            )
        self.assertFalse(res["success"])
        self.assertTrue(res["repoCreated"])
        self.assertFalse(res["pushed"])
        self.assertEqual(res["url"], "https://github.com/alice/push-fail")
        self.assertIn("https://github.com/alice/push-fail", res["error"])

    def test_dry_run_and_validation_errors(self):
        target = self.ws / "dry_proj"
        with mock.patch("urllib.request.urlopen") as m:
            res = handle_git_project_create(
                {
                    "path": str(target),
                    "name": "dry-proj",
                    "createReadme": True,
                    "createGitignore": True,
                    "dryRun": True,
                    "githubToken": "tok",
                }
            )
        m.assert_not_called()
        self.assertTrue(res["success"], res)
        self.assertTrue(res["dryRun"])
        self.assertFalse(target.exists())
        self.assertEqual(res["filesToCreate"], ["README.md", ".gitignore"])

        self.assertFalse(handle_git_project_create({"path": str(target), "name": "bad/name", "githubToken": "t"})["success"])
        self.assertFalse(handle_git_project_create({"path": str(target), "name": "ok", "defaultBranch": "-bad", "githubToken": "t"})["success"])
        self.assertFalse(handle_git_project_create({"path": str(target), "name": "ok", "homepage": "ftp://x", "githubToken": "t"})["success"])
        self.assertFalse(handle_git_project_create({"path": str(target), "name": "ok", "topics": "Bad Topic", "githubToken": "t"})["success"])

    def test_mcp_create_project_requires_dry_run(self):
        target = self.ws / "mcp_proj"
        with mock.patch.dict("os.environ", {"GITHUB_TOKEN": "tok"}):
            with self.assertRaises(mcp_tools.DevGitError):
                mcp_tools.create_project(path=str(target), name="mcp-proj", dry_run=False)
            out = json.loads(mcp_tools.create_project(path=str(target), name="mcp-proj", dry_run=True))
            self.assertTrue(out["dryRun"])
        self.assertNotIn("githubToken", mcp_tools.create_project.__code__.co_varnames)


if __name__ == "__main__":
    unittest.main()
