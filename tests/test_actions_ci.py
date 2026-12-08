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

from devgit.core.git import get_workspace_root, set_workspace_root
from devgit.modules.actions_ci import (
    handle_git_actions_jobs,
    handle_git_actions_rerun,
    handle_git_actions_runs,
)


def git(path, *args):
    return subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True)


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
        url, code, "err", headers or {}, io.BytesIO(json.dumps(payload).encode("utf-8"))
    )


class TestActionsCi(unittest.TestCase):
    def setUp(self):
        self.addCleanup(set_workspace_root, get_workspace_root())
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()
        ws = root / "ws"
        self.repo = ws / "app1"
        self.repo.mkdir(parents=True)
        git(self.repo, "init", "-b", "main")
        git(self.repo, "remote", "add", "origin", "https://github.com/acme/app1.git")
        set_workspace_root(ws)

    def test_list_runs_workspace_and_filters(self):
        def fake_urlopen(req, timeout=None):
            self.assertIn("actions/runs", req.full_url)
            self.assertIn("branch=main", req.full_url)
            return FakeResponse(200, {
                "workflow_runs": [
                    {
                        "id": 99,
                        "name": "CI",
                        "display_title": "feat: test",
                        "head_branch": "main",
                        "head_sha": "abcdef123456",
                        "event": "push",
                        "status": "completed",
                        "conclusion": "failure",
                        "run_number": 5,
                        "html_url": "https://github.com/acme/app1/actions/runs/99",
                        "actor": {"login": "alice"},
                        "created_at": "2026-12-01T00:00:00Z",
                        "updated_at": "2026-12-01T00:01:00Z",
                    }
                ]
            })

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            res = handle_git_actions_runs({"repoPath": "all", "branch": "main", "githubToken": "tok"})

        self.assertTrue(res["success"], res)
        self.assertEqual(len(res["runs"]), 1)
        self.assertEqual(res["runs"][0]["headSha"], "abcdef1")
        self.assertEqual(res["runs"][0]["conclusion"], "failure")

    def test_jobs_lists_failed_steps(self):
        def fake_urlopen(req, timeout=None):
            return FakeResponse(200, {
                "jobs": [
                    {
                        "id": 1,
                        "name": "test (3.12)",
                        "status": "completed",
                        "conclusion": "failure",
                        "html_url": "https://github.com/acme/app1/actions/runs/99/job/1",
                        "steps": [
                            {"name": "Checkout", "conclusion": "success"},
                            {"name": "Run unittest", "conclusion": "failure"},
                        ],
                    }
                ]
            })

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            res = handle_git_actions_jobs({"repoPath": str(self.repo), "runId": 99})

        self.assertTrue(res["success"], res)
        self.assertEqual(res["jobs"][0]["failedSteps"], ["Run unittest"])

    def test_rerun_requires_token_and_reports_403(self):
        no_tok = handle_git_actions_rerun({"repoPath": str(self.repo), "runId": 99})
        self.assertFalse(no_tok["success"])
        self.assertIn("token", no_tok["error"])

        with mock.patch(
            "urllib.request.urlopen",
            side_effect=http_error("https://api.github.com/repos/acme/app1/actions/runs/99/rerun-failed-jobs", 403, {"message": "Must have admin or write permissions"}),
        ):
            denied = handle_git_actions_rerun({"repoPath": str(self.repo), "runId": 99, "githubToken": "tok"})
        self.assertFalse(denied["success"])
        self.assertEqual(denied["httpStatus"], 403)
        self.assertIn("Must have admin or write permissions", denied["error"])

        def ok_urlopen(req, timeout=None):
            self.assertEqual(req.get_method(), "POST")
            self.assertTrue(req.full_url.endswith("/runs/99/rerun-failed-jobs"))
            return FakeResponse(201, {})

        with mock.patch("urllib.request.urlopen", side_effect=ok_urlopen):
            ok = handle_git_actions_rerun({"repoPath": str(self.repo), "runId": 99, "githubToken": "tok"})
        self.assertTrue(ok["success"], ok)


if __name__ == "__main__":
    unittest.main()
