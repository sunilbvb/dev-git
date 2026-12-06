import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from devgit.core.git import set_workspace_root, get_workspace_root
from devgit.core.jobs import get_job
from devgit.modules.checks import handle_git_checks_detect, handle_git_checks_run


def git(path, *args):
    return subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True)


def wait_for_job(job_id, timeout=120):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = get_job(job_id)
        if job and job["status"] in ("success", "error"):
            return job
        time.sleep(0.2)
    raise AssertionError(f"Job {job_id} did not finish")


PASSING_TEST = """import unittest

class TestOk(unittest.TestCase):
    def test_ok(self):
        self.assertTrue(True)
"""

FAILING_TEST = """import unittest

class TestBroken(unittest.TestCase):
    def test_broken(self):
        self.assertEqual(1, 2)
"""


class TestChecksRunner(unittest.TestCase):
    def setUp(self):
        self.addCleanup(set_workspace_root, get_workspace_root())
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()

        self.good = self._python_repo(root / "good_py", PASSING_TEST)
        self.bad = self._python_repo(root / "bad_py", FAILING_TEST)

        self.flutter = root / "flutter_app"
        self.flutter.mkdir()
        git(self.flutter, "init", "-b", "main")
        (self.flutter / "pubspec.yaml").write_text(
            "name: flutter_app\ndependencies:\n  flutter:\n    sdk: flutter\n"
        )
        (self.flutter / "test").mkdir()
        pkg = self.flutter / "packages" / "core"
        (pkg / "test").mkdir(parents=True)
        (pkg / "pubspec.yaml").write_text("name: core\ndependencies:\n  meta: ^1.0.0\n")

        self.node = root / "node_app"
        self.node.mkdir()
        git(self.node, "init", "-b", "main")
        (self.node / "package.json").write_text(json.dumps({
            "scripts": {"lint": "eslint .", "test": "jest", "build": "rm -rf /"}
        }))

        set_workspace_root(root)

    def _python_repo(self, repo, test_body):
        (repo / "tests").mkdir(parents=True)
        git(repo, "init", "-b", "main")
        (repo / "pyproject.toml").write_text("[project]\nname = 'x'\n")
        (repo / "tests" / "__init__.py").write_text("")
        (repo / "tests" / "test_sample.py").write_text(test_body)
        return repo

    def _checks_for(self, res, repo):
        return next(r["checks"] for r in res["repos"] if r["repo"] == str(repo))

    def test_detects_allowlisted_commands(self):
        res = handle_git_checks_detect({})
        self.assertTrue(res["success"], res)
        self.assertEqual(len(res["repos"]), 4)

        flutter = self._checks_for(res, self.flutter)
        commands = {(c["kind"], tuple(c["command"]), c["cwd"]) for c in flutter}
        self.assertIn(("analyze", ("flutter", "analyze"), "."), commands)
        self.assertIn(("test", ("flutter", "test"), "."), commands)
        self.assertIn(("test", ("dart", "test"), "packages/core"), commands)

        node = self._checks_for(res, self.node)
        self.assertEqual({tuple(c["command"]) for c in node}, {("npm", "run", "lint"), ("npm", "test")})

        py = self._checks_for(res, self.good)
        self.assertEqual(py[0]["kind"], "test")
        self.assertEqual(py[0]["command"][:2], ["python3", "-m"])

    def test_detect_rejects_unknown_repo(self):
        self.assertFalse(handle_git_checks_detect({"repoPaths": ["/tmp"]})["success"])
        self.assertFalse(handle_git_checks_run({"repoPaths": []})["success"])
        self.assertFalse(handle_git_checks_run({"repoPaths": [str(self.good)], "kinds": ["deploy"]})["success"])

    def test_run_passing_repo_succeeds(self):
        res = handle_git_checks_run({"repoPaths": [str(self.good)], "kinds": ["test"]})
        self.assertTrue(res["success"], res)
        job = wait_for_job(res["jobId"])
        self.assertEqual(job["status"], "success", job["output"])
        self.assertEqual(job["results"][0]["status"], "passed")
        self.assertEqual(job["results"][0]["exitCode"], 0)
        self.assertEqual(job["summary"]["passed"], 1)

    def test_run_with_failure_marks_job_error(self):
        res = handle_git_checks_run({"repoPaths": [str(self.bad), str(self.good)], "kinds": ["test"]})
        job = wait_for_job(res["jobId"])
        self.assertEqual(job["status"], "error")
        by_repo = {r["repoName"]: r["status"] for r in job["results"]}
        self.assertEqual(by_repo, {"bad_py": "failed", "good_py": "passed"})
        self.assertIn("=== Summary: 1 passed, 1 failed", job["output"])

    def test_stop_on_failure(self):
        res = handle_git_checks_run({
            "repoPaths": [str(self.bad), str(self.good)], "kinds": ["test"], "stopOnFailure": True
        })
        job = wait_for_job(res["jobId"])
        self.assertEqual([r["repoName"] for r in job["results"]], ["bad_py"])


if __name__ == "__main__":
    unittest.main()
