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

from devgit.core.git import set_workspace_root, get_workspace_root
from devgit.modules.pull_requests import (
    handle_git_pr_create,
    parse_remote_url,
    serve_git_pr_preview,
)


def git(path, *args):
    return subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True)


def commit(repo, name, message):
    (repo / name).write_text(message)
    git(repo, "add", ".")
    git(repo, "commit", "-m", message)


class FakeResponse:
    def __init__(self, status, payload):
        self.status = status
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def http_error(url, code, payload):
    return urllib.error.HTTPError(url, code, "err", {}, io.BytesIO(json.dumps(payload).encode("utf-8")))


class TestParseRemoteUrl(unittest.TestCase):
    def test_formats(self):
        expected = {"host": "github.com", "owner": "acme", "repo": "app"}
        for url in (
            "https://github.com/acme/app.git",
            "https://github.com/acme/app",
            "https://x-access-token@github.com/acme/app.git",
            "git@github.com:acme/app.git",
            "ssh://git@github.com/acme/app.git",
            "ssh://git@github.com:22/acme/app",
        ):
            self.assertEqual(parse_remote_url(url), expected, url)

    def test_rejects_non_github_shapes(self):
        for url in ("", "/local/path/repo.git", "file:///tmp/x.git", "https://github.com/acme", "https://github.com/a/b/c"):
            self.assertIsNone(parse_remote_url(url), url)


class TestPullRequests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(set_workspace_root, get_workspace_root())
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()
        self.remote = root / "remote.git"
        git(root, "init", "--bare", "-b", "main", str(self.remote))

        ws = root / "ws"
        self.repo = ws / "pr_repo"
        self.repo.mkdir(parents=True)
        git(self.repo, "init", "-b", "main")
        git(self.repo, "config", "user.email", "test@example.com")
        git(self.repo, "config", "user.name", "Tester")
        commit(self.repo, "a.txt", "chore: init")
        git(self.repo, "branch", "develop")
        git(self.repo, "remote", "add", "origin", str(self.remote))
        git(self.repo, "push", "origin", "main", "develop")
        git(self.repo, "checkout", "-b", "feature/login-page")
        commit(self.repo, "b.txt", "feat(auth): add login form")
        commit(self.repo, "c.txt", "fix: validate email")
        set_workspace_root(ws)

    def _use_github_origin(self):
        # Preview/create read owner/repo from origin; pushes go to the local bare repo via pushurl.
        git(self.repo, "remote", "set-url", "origin", "https://github.com/acme/app.git")
        git(self.repo, "remote", "set-url", "--push", "origin", str(self.remote))

    def test_preview_defaults(self):
        res = serve_git_pr_preview(f"/api/git/pr/preview?repoPath={self.repo}")
        self.assertTrue(res["success"], res)
        self.assertEqual(res["head"], "feature/login-page")
        self.assertEqual(res["base"], "develop")
        self.assertEqual(res["title"], "feat: login page")
        self.assertEqual(len(res["commits"]), 2)
        self.assertIn("### Features", res["body"])
        self.assertIn("**auth:** add login form", res["body"])
        self.assertFalse(res["pushed"])
        self.assertEqual(res["unpushedCount"], 2)
        self.assertIsNone(res["remote"])  # local bare path is not a GitHub URL

    def test_preview_single_commit_uses_subject_and_tracks_push(self):
        git(self.repo, "checkout", "develop")
        git(self.repo, "checkout", "-b", "bugfix/x")
        commit(self.repo, "d.txt", "fix: one thing")
        git(self.repo, "push", "origin", "bugfix/x")
        self._use_github_origin()
        res = serve_git_pr_preview(f"/api/git/pr/preview?repoPath={self.repo}&base=main")
        self.assertTrue(res["success"], res)
        self.assertEqual(res["title"], "fix: one thing")
        self.assertTrue(res["pushed"])
        self.assertTrue(res["upToDate"])
        self.assertEqual(res["remote"], {"host": "github.com", "owner": "acme", "repo": "app"})

    def test_preview_errors(self):
        self.assertFalse(serve_git_pr_preview("/api/git/pr/preview?repoPath=/nope")["success"])
        res = serve_git_pr_preview(f"/api/git/pr/preview?repoPath={self.repo}&head=-x")
        self.assertFalse(res["success"])
        res = serve_git_pr_preview(f"/api/git/pr/preview?repoPath={self.repo}&head=develop&base=develop")
        self.assertFalse(res["success"])

    def test_create_requires_token(self):
        self._use_github_origin()
        res = handle_git_pr_create({"repoPath": str(self.repo), "head": "feature/login-page",
                                    "base": "develop", "title": "t"})
        self.assertFalse(res["success"])
        self.assertIn("token", res["error"])

    def test_create_pushes_and_opens_pr(self):
        self._use_github_origin()
        calls = []

        def fake_urlopen(req, timeout=None):
            calls.append(req)
            return FakeResponse(201, {"html_url": "https://github.com/acme/app/pull/7", "number": 7})

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            res = handle_git_pr_create({
                "repoPath": str(self.repo), "head": "feature/login-page", "base": "develop",
                "title": "feat: login page", "body": "Body", "draft": True, "githubToken": "tok123",
            })
        self.assertTrue(res["success"], res)
        self.assertEqual(res["number"], 7)
        self.assertFalse(res["existing"])
        req = calls[0]
        self.assertEqual(req.full_url, "https://api.github.com/repos/acme/app/pulls")
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(req.get_header("Authorization"), "Bearer tok123")
        sent = json.loads(req.data.decode("utf-8"))
        self.assertEqual(sent, {"title": "feat: login page", "head": "feature/login-page",
                                "base": "develop", "body": "Body", "draft": True})
        # Branch was pushed to the (local) remote.
        refs = subprocess.run(["git", "-C", str(self.remote), "branch"], capture_output=True, text=True).stdout
        self.assertIn("feature/login-page", refs)

    def test_create_returns_existing_pr_on_422(self):
        self._use_github_origin()

        def fake_urlopen(req, timeout=None):
            if req.get_method() == "POST":
                raise http_error(req.full_url, 422, {
                    "message": "Validation Failed",
                    "errors": [{"message": "A pull request already exists for acme:feature/login-page."}],
                })
            self.assertIn("head=acme%3Afeature%2Flogin-page", req.full_url)
            return FakeResponse(200, [{"html_url": "https://github.com/acme/app/pull/3", "number": 3}])

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            res = handle_git_pr_create({
                "repoPath": str(self.repo), "head": "feature/login-page", "base": "develop",
                "title": "t", "githubToken": "tok", "push": False,
            })
        self.assertTrue(res["success"], res)
        self.assertTrue(res["existing"])
        self.assertEqual(res["number"], 3)

    def test_create_reports_github_error(self):
        self._use_github_origin()

        def fake_urlopen(req, timeout=None):
            raise http_error(req.full_url, 401, {"message": "Bad credentials"})

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            res = handle_git_pr_create({
                "repoPath": str(self.repo), "head": "feature/login-page", "base": "develop",
                "title": "t", "githubToken": "tok", "push": False,
            })
        self.assertFalse(res["success"])
        self.assertIn("Bad credentials", res["error"])
        self.assertNotIn("tok", res["error"].replace("token", ""))

    def test_create_rejects_non_github_origin(self):
        res = handle_git_pr_create({
            "repoPath": str(self.repo), "head": "feature/login-page", "base": "develop",
            "title": "t", "githubToken": "tok", "push": False,
        })
        self.assertFalse(res["success"])
        self.assertIn("GitHub", res["error"])

    def test_create_never_sends_token_to_other_hosts(self):
        git(self.repo, "remote", "set-url", "origin", "https://git.example.com/acme/app.git")
        with mock.patch("urllib.request.urlopen") as urlopen:
            res = handle_git_pr_create({
                "repoPath": str(self.repo), "head": "feature/login-page", "base": "develop",
                "title": "t", "githubToken": "tok", "push": False,
            })
        self.assertFalse(res["success"])
        self.assertIn("github.com", res["error"])
        urlopen.assert_not_called()


if __name__ == "__main__":
    unittest.main()
