import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from devgit.core.git import set_workspace_root, get_workspace_root
from devgit.modules import autofetch
from devgit.modules.autofetch import (
    run_autofetch_once,
    serve_git_autofetch_status,
    handle_git_autofetch_config,
)


def git(path, *args):
    return subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True)


def configure(repo):
    git(repo, "config", "user.email", "test@example.com")
    git(repo, "config", "user.name", "Tester")


class TestAutofetch(unittest.TestCase):
    def setUp(self):
        self.addCleanup(set_workspace_root, get_workspace_root())
        self.addCleanup(autofetch._reset_state)
        autofetch._reset_state()

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name).resolve()

        self.remote = base / "remote.git"
        subprocess.run(["git", "init", "--bare", "-b", "main", str(self.remote)], check=True, capture_output=True)

        # Clone A lives in the workspace; clone B pushes from outside it.
        self.workspace = base / "workspace"
        self.workspace.mkdir()
        seed = base / "seed"
        subprocess.run(["git", "clone", str(self.remote), str(seed)], check=True, capture_output=True)
        configure(seed)
        git(seed, "checkout", "-b", "main")
        (seed / "a.txt").write_text("a")
        git(seed, "add", ".")
        git(seed, "commit", "-m", "init")
        git(seed, "push", "-u", "origin", "main")

        self.clone_a = self.workspace / "clone_a"
        subprocess.run(["git", "clone", str(self.remote), str(self.clone_a)], check=True, capture_output=True)
        self.clone_b = seed

        set_workspace_root(self.workspace)

    def _push_from_b(self, name):
        (self.clone_b / name).write_text(name)
        git(self.clone_b, "add", ".")
        git(self.clone_b, "commit", "-m", f"add {name}")
        git(self.clone_b, "push", "origin", "main")

    def test_newly_behind_after_remote_push(self):
        self._push_from_b("b.txt")

        first = run_autofetch_once()
        self.assertTrue(first["success"], first)
        row = next(r for r in first["repos"] if r["name"] == "clone_a")
        self.assertEqual(row["behind"], 1)
        self.assertTrue(row["newlyBehind"])
        self.assertEqual(row["error"], "")

        second = run_autofetch_once()
        row = next(r for r in second["repos"] if r["name"] == "clone_a")
        self.assertEqual(row["behind"], 1)
        self.assertEqual(row["previousBehind"], 1)
        self.assertFalse(row["newlyBehind"])
        self.assertGreater(second["runId"], first["runId"])

        status = serve_git_autofetch_status("/api/git/autofetch/status")
        self.assertEqual(status["runId"], second["runId"])
        self.assertEqual(status["behindCount"], 1)
        self.assertEqual(status["newlyBehindCount"], 0)

    def test_first_run_does_not_flag_old_lag(self):
        self._push_from_b("b.txt")
        git(self.clone_a, "fetch")  # already behind before auto-fetch starts
        res = run_autofetch_once()
        row = next(r for r in res["repos"] if r["name"] == "clone_a")
        self.assertEqual(row["behind"], 1)
        self.assertFalse(row["newlyBehind"])

    def test_config_clamps_interval_and_hides_token(self):
        res = handle_git_autofetch_config({"intervalMinutes": 1, "githubToken": "secret-token"})
        self.assertTrue(res["success"], res)
        self.assertEqual(res["config"]["intervalMinutes"], autofetch.MIN_INTERVAL_MINUTES)
        self.assertTrue(res["config"]["hasToken"])
        self.assertNotIn("secret-token", repr(res))

        res = handle_git_autofetch_config({"intervalMinutes": 9999, "githubToken": ""})
        self.assertEqual(res["config"]["intervalMinutes"], autofetch.MAX_INTERVAL_MINUTES)
        self.assertTrue(res["config"]["hasToken"])  # empty token keeps the stored one

        self.assertFalse(handle_git_autofetch_config({"intervalMinutes": "abc"})["success"])

    def test_enable_runs_and_disable_stops_thread(self):
        self._push_from_b("b.txt")
        handle_git_autofetch_config({"enabled": True, "intervalMinutes": 10})
        thread = autofetch._THREAD
        self.assertIsNotNone(thread)
        self.assertTrue(thread.is_alive())

        # The loop fetches immediately on enable.
        for _ in range(200):
            if serve_git_autofetch_status("")["runId"] >= 1:
                break
            thread.join(0.05)
        self.assertGreaterEqual(serve_git_autofetch_status("")["runId"], 1)

        handle_git_autofetch_config({"enabled": False})
        thread.join(30)
        self.assertFalse(thread.is_alive())


if __name__ == "__main__":
    unittest.main()
